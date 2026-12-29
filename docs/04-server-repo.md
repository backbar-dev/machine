# Server Repo Structure

Each VPS has its own git repo, created from
[Theatre](https://github.com/backbar-dev/theatre),
which has this scaffold wired in as the `scaffold/` submodule. The files a
server repo must carry outside `scaffold/` (its CI workflows, the `scripts/`
shims, the ignore rules) are the scaffold's canonical set under
`server-files/`, kept in step by `scripts/check-server-files.sh`; see
[14-server-tooling.md](14-server-tooling.md).

## Creating a server repo

Create the repo from
[Theatre](https://github.com/backbar-dev/theatre)
on GitHub ("Use this template"). It already carries the scaffold as a
submodule over HTTPS, which the release tree requires
([15-release-tree.md](15-release-tree.md)). If you add the submodule by hand,
use the HTTPS URL:

```bash
git submodule add https://github.com/backbar-dev/machine.git scaffold
```

Then run `bash scripts/setup.sh`, which lists what to fill in and in what
order: commit signing, the encryption keys in `.sops.yaml`, the inventory
(`cp ansible/hosts.example ansible/hosts`), and the domain, which goes into
the encrypted root settings rather than a plaintext `.env`:

```bash
printf '%s' example.org | bash scripts/set-app-secret.sh --root DOMAIN
```

## Structure

```
server-myserver/
├── scaffold/                    ← vps-scaffold submodule
├── apps/
│   └── myapp/
│       ├── docker-compose.yml   ← pulls image from Docker Hub
│       ├── .env.example         ← committed: lists required vars (no values)
│       └── myapp.caddy          ← Caddy routing snippet
├── Caddyfile                    ← base Caddy config
├── .generated/caddy/            ← rendered bundle (committed, CI-checked)
│   ├── apps.caddy               ← all app routes, mounted into Caddy
│   ├── networks.yml             ← per-app proxy-network wiring
│   ├── route-access.tsv         ← each site's access rules, for the auth service
│   ├── app-roles.tsv            ← each app's roles and paths, for the auth service
│   └── member-readers.tsv       ← the groups each app may read, for the auth service
├── Caddyfile.local              ← local dev (self-signed certs)
├── docker-compose.yml           ← includes scaffold base + each app
├── docker-compose.override.yml.example
├── .env.example                 ← committed: DOMAIN, ACME_EMAIL
├── .sops.yaml                   ← SOPS recipients (docs/13)
├── secrets/                     ← SOPS-encrypted env files, rendered at deploy
├── .gitignore
└── ansible/
    └── hosts.example
```

## Adding an app

Each copy has a folder in `apps/`. The web service takes the folder's
name, so `apps/myapp/` serves requests through the service `myapp`.

If the author supplies `backbar.yaml`, use
[the declaration and the server's decisions](#an-app-declared-in-backbaryaml)
even for an image built outside Backbar. Machine writes the Compose file,
the settings example and, for a web app, the Caddy site. If the author
supplies Compose and Caddy files instead, see
[Writing an app's files by hand](#writing-an-apps-files-by-hand).

Networking is generated, not hand-written: the scaffold gives every app its own
private proxy network (`myapp_proxy`), attaches Caddy to all of them, and each
app only to its own. Apps can never reach each other's backends or forge the
`Remote-*` auth headers. Don't add proxy networks to app compose files; private
backend networks (app ↔ its own db) are yours to define as usual.

### An app built from Gas

For a Gas app with `backbar.yaml`, get the reviewed declaration and the
image pinned by digest from the author. Confirm the address and who needs
each role. Use the [declaration and this server's decisions](#an-app-declared-in-backbaryaml)
once the server runs a release that supports the app.

### An older JSON handover

Use `register-app.py` for an existing `handover.json`. The file holds the
published image pinned by digest, the app's declaration (the same object its
image carries in the label `org.vps-app-kit.declaration`), the server bundle
from the app's `deploy/apps/<name>/` unchanged, the setting names, the
address, who the author wants to hold each role, and the outside accounts the
app uses. It holds no secret.

From the server repo, check the file and write the app's folder:

```bash
python3 scaffold/scripts/server/register-app.py --check handover.json
python3 scaffold/scripts/server/register-app.py handover.json
```

The script writes `apps/<name>/`: the compose file with the image pinned by
digest, the `.caddy` snippet and `.env.example` as the app generated them,
`backup.env.example` when the app has one, and `accounts.yaml`
([handover.md](handover.md)) with the accounts the author declared and
the owner, payer and vault item left for you to fill in. It refuses a
handover that lists a hard-to-undo decision nobody has confirmed, a role
mapping that does not match the app's declared roles, a credential's value
in `.env.example`, a brace in a snippet comment, a published port, and an
existing `apps/<name>/` unless `--force` is given. It never commits and never
sets a secret. It then lists the steps that remain: the `include:` line, the
route render, each setting with `set-app-secret.sh`, the backup settings,
DNS, and the roles to give on the sign-in service's admin pages. Review the
folder with `git diff` before committing it.

### An existing image

For a container image supplied on its own, such as Uptime Kuma, the server
owner or an assistant writes a short `handover.yaml`. `register-app.py`
checks the handover and writes `apps/<name>/` with the CIS §5 block filled in.

```bash
python3 scaffold/scripts/server/register-app.py --check handover.yaml
python3 scaffold/scripts/server/register-app.py handover.yaml
```

[adding-an-existing-image.md](adding-an-existing-image.md) describes the
format, and gives the recipe for making an image meet the rules: running as a
uid of its own, finding the paths it writes with `docker diff`, a read-only
root with tmpfs and named volumes, an entrypoint that chowns, a health check
for an image without curl, and a small wrapper image when nothing else
works. Uptime Kuma is the worked example.

### An app declared in backbar.yaml

In the server repository, create `apps/<copy>/` using the copy's name for
`<copy>`. Put the app's `backbar.yaml` there. The server owner records
the pinned image and the grants for this copy in `backbar-decisions.yaml`
beside it. [The definition](../spec/backbar-yaml/v1/README.md) describes
both files. From the repository root, check the pair and generate the copy.

```bash
python3 scaffold/scripts/server/check-backbar.py <copy>
python3 scaffold/scripts/server/render-backbar-compose.py <copy>
```

The check refuses an ask that has no grant and names the line to add under
`grants:`, and it refuses an unused grant. The server alone can grant a
local port for its own publishers without an app request. Regenerate the
compose file after changing `backbar.yaml` or `backbar-decisions.yaml`.
Changes to the server's time zone or mail relay in `ansible/inventory.yml`
also require a new render. Each container runs as the copy's own uid with
a read-only root, the storage folders become named volumes or memory folders,
and the services of A5 share an internal network with the web service alone.
No value from the two files passes through Compose's own `$` substitution,
which would read the server's `.env`. The values are in files Compose reads
raw: `settings.defaults`, the copy's `.env`, and `<service>.environment` for
the literal values. A value that names one of the copy's settings as
`${NAME}` is listed in `environment.plan`, and the deploy fills it from the
copy's own `.env`, or from the setting's default when the `.env` sets none.
A setting with neither is empty, and never comes from the server's `.env`. Every
other `$` in a command or health check is written as `$$`.

Add `apps/<copy>/docker-compose.yml` to the `include:` list in the root
`docker-compose.yml`. Render the routes, then check the copies and the
generated bundle.

```bash
bash scaffold/docker/render-caddy-routes.sh
python3 scaffold/scripts/server/render-backbar-compose.py --check
bash scaffold/scripts/server/check-generated-sync.sh
```

A new copy needs an administrator's SSH signature under
[the two-signature rule](../spec/backbar-yaml/v1/README.md#a71-how-a-change-is-accepted-the-two-signature-rule).
For an image update, change the pin in `backbar-decisions.yaml` and repeat
the checks and rendering steps. Review the inputs and generated files
together. A change to the generated Compose file alone fails the check.

For a web app, the Compose renderer writes `apps/<copy>/<copy>.caddy` from
`routes` and the grants, as A3 and A9 of the definition describe. The
site refuses a path outside the app's list, a dot segment and a `_method`
query key before it tries any route. Each address and folder has one handle,
chosen by the request's path alone, and a method that no route on it allows
is answered 405 there. Public routes, webhooks, openings and addresses
with capitals answer only their exact spelling. Another spelling of a
webhook or an address with capitals returns 404 before the proxy tries
a folder. Other routes answer their name in any letter case, with a format
suffix or a final slash. `render-caddy-routes.sh` bundles the
site as it bundles any other app's snippet. It adds the cookie rename once
for every such copy. The copy's records in the gateway's roles manifest come from
`backbar.yaml`. Never edit the site: a copy whose site differs from a fresh
render is held at the deploy and refused in CI.

For each webhook, grant the exact path and methods with `check: app` and
a reason. The app checks the sender before it acts. Declare its key as a
confidential setting in `backbar.yaml` and supply it like the copy's other
secrets. The proxy holds no key for the sender. See the
[webhook example](../spec/backbar-yaml/v1/examples/valid/webhooks.backbar-decisions.yaml).

Before each deploy, and in the server's CI, `check-app-declarations.py` holds
such a copy back when its two files fail these checks, when its compose file
or `.env.example` differs from a fresh render, or when its image carries the
label `run.backbar.declaration` and that declaration, read as JSON, differs
from the copy's `backbar.yaml`. Both files and the label are refused before
they are parsed when they nest more than 32 deep, and the check of one copy
that takes more than two minutes holds that copy. An image without the label
is accepted, and the check notes that the server's administrator wrote the
declaration. Verification happens in the server repository's CI: the check
there notes whether the image carries the attestation that Circuit's
`app-ci.yml` signs from its main branch or a release tag, for a build of the
image's own repository and for that exact label. The deploy never asks, so
the server holds no GitHub token for it, and a digest CI has not seen is
recorded as connected until CI has checked it. Being verified widens nothing
the server allows, and an image that is not verified runs as a connected
app. A check that fails on one copy holds that copy and no other.

The renderer writes `backup.plan` when the copy has files or database
dumps to back up, or needs to list cache volumes or volumes excluded from
backup. Version 1 has four methods. A `data` volume that states no
`backup` uses `files`. A volume with `backup: files` or `backup: sqlite` is
a folder of `BACKUP_PATHS`. Each file in it that begins with the SQLite
header is copied through SQLite's online backup, and `X-wal`, `X-shm` and
`X-journal` are left out only beside such a database `X`; every other file
is copied as it stands. Each database is copied at its own moment, so
databases the app writes together may not agree with each other in a copy.
A `sqlite` folder is also listed in `SQLITE_REQUIRED`, and a night that
finds no SQLite database in it fails, though its other files are still
saved. The file restore and its preview check that the selected snapshot
has a staged database for each required folder. If one is missing, the
restore stops before replacing files or stopping the app. The recovery drill
checks each required folder too. The other files remain available through
`restic restore <id> --target <empty-folder>`.
The plan's comments carry each folder's line of the report, and a database
engine with no `data` folder is said to keep nothing between restarts. Each service whose storage has
`backup: postgres` is one entry of `BACKUP_DUMPS`, so two PostgreSQL
services are dumped and restored separately, each into its own snapshot. A
volume with `backup: none` is listed in `UNBACKED_VOLUMES`, and the backup
coverage report shows it as not backed up by the platform. A volume of
kind `cache` is never backed up.

To restore one app, run `/opt/backup/restore.sh` as root on the server.
The laptop command `scripts/restore.sh` [rebuilds the whole
server](09-recovery.md#the-rebuild-drill). Start by listing the copy's
snapshots. The list shows each one's ID, time in UTC, host, app version and
data fingerprint.

```bash
/opt/backup/restore.sh --service <copy> --list
```

For a files-only plan that requires SQLite, replace `<id>` with a snapshot
ID from the list to preview the restore.

```bash
/opt/backup/restore.sh --service <copy> --component @files --snapshot <id> --dry-run
```

Stop the app and its workers before restoring. For a PostgreSQL restore,
keep PostgreSQL running and disconnect all other clients of the database,
including read-only clients.

- **Files only.** For the SQLite snapshot you previewed, omit `--dry-run`
  to restore all folders from that snapshot. For the latest file snapshot,
  run `/opt/backup/restore.sh --service <copy>`. Other files-only plans
  support only the latest snapshot.
- **With PostgreSQL.** `/opt/backup/restore.sh --service <copy>` restores
  the latest snapshot of each dump, then the latest files if present.
  If the plan requires SQLite data, the full restore first checks the
  selected file snapshot for a database in every required folder.
  A missing copy stops the restore
  before changing that app's PostgreSQL databases. Use `--component <name>`
  for one dump, named by its Compose service, or `--component @files` for
  just the folders.

Each snapshot also records the version of the app that made it, as two tags.
`backbar.image=` holds the image that the app's container was running, and
`backbar.data=` holds that image's `run.backbar.data` label, which identifies
its data definition. The version is recorded only when `SERVICE_NAME` in the
backup's service file is the name of the app's Compose service.

A value is recorded as `unknown` when the backup cannot read it, when the app
has more than one container or one that has never started, and when the app's
container is replaced during the backup. The backup still completes. Reading
the version takes at most a minute of a backup run, even if Docker does not
answer.

`/opt/backup/restore.sh --service <copy> --list` shows the version beside each
snapshot, with each long identifier shortened to 12 characters. Retention does
not read these tags.

For an older backup with both dumps and files, match the host and UTC
timestamp tag. Pass each dump ID with `--component <name> --snapshot <id>`.
Then pass the separate file ID with `--component @files --snapshot <id>`.
Check the restored data together before restarting the app and its workers.

Each dump loads into a separate database in one transaction. The load
stops at the first error. The restore checks for the completion line from
`pg_dump` and verifies the database before renaming it into place.
If a later dump or the file restore fails, databases already restored
stay in place.

The restore holds the deploy and backup locks throughout. A PostgreSQL
service must set `POSTGRES_DB` to a plain name of the app's own, of at most
34 characters in lower-case letters, digits and `_`, such as
`POSTGRES_DB: records`, because a restore cannot replace the databases
`postgres`, `template0` and `template1`. A service may not be named `files`
or contain `--`, and a copy's name may not begin with `deploy-`. The plan alone decides what is
taken: it sets `BACKUP_PATHS`, the dumps, `BACKUP_EXCLUDE` and `OPTIONAL`,
and the secrets file cannot override them. At deploy, after the declaration
gate, the plan's settings are added to the copy's restic service file, so
`secrets/backup/services/<copy>.env.sops` needs to hold only
`RESTIC_REPOSITORY` and `RESTIC_PASSWORD`, and may add
`BACKUP_INTERVAL_HOURS` to back the copy up less often than every hour. Set
them with
`bash scripts/set-app-secret.sh --prompt --backup --create <copy> RESTIC_REPOSITORY`,
and the same for `RESTIC_PASSWORD`. On a server that keeps backups, the
backup coverage check fails until that file exists, because the plan says
what to back up but not where.

### Writing an app's files by hand

**`apps/myapp/docker-compose.yml`** — pull image and apply the CIS Docker §5
runtime hardening block (see below):
```yaml
services:
  myapp:
    image: yourorg/myapp:1.2.3@sha256:…   # pin a digest, never :latest
    restart: unless-stopped
    env_file: ./.env
    # --- CIS Docker §5 runtime hardening ---
    user: "10001:10001"          # match the image's non-root user or use a dedicated high UID
    cap_drop: [ALL]              # drop all caps, add back only what you need
    security_opt:
      - no-new-privileges:true
    read_only: true              # immutable root fs; writable paths via tmpfs/volumes
    tmpfs: [/tmp]
    mem_limit: 256m              # limit this container to 256 MiB
    pids_limit: 256              # fork-bomb guard
    healthcheck:
      test: ["CMD", "…"]
      interval: 15s
      timeout: 5s
      retries: 3
    # ----------------------------------------
```

Never use a host account's UID, including the deploy account's UID 1000.

If the app keeps data in a named volume, add a backup service for the volume
([03-provisioning-a-server.md](03-provisioning-a-server.md), step 9). If the
volume holds nothing worth keeping, list it in `backup/exempt-volumes.txt`
with the reason. `check-server-files.sh` warns about a volume that has
neither ([14-server-tooling.md](14-server-tooling.md), "Backup coverage").

### Container hardening (CIS Docker §5)

Every app container should carry the block above. These controls are verified on
the running stack by `scaffold/ansible/audit-compose.yml` and linted in CI, so a
container that skips them shows up as a finding. The rules:

| Control | Why |
|---------|-----|
| `image: …@sha256:` digest, never `:latest` | reproducible, tamper-evident pulls (Renovate, run by the fleet's self-hosted runner, opens the bump pull requests) |
| `user:` non-root | a container escape lands as an unprivileged user |
| `cap_drop: [ALL]` (+ minimal `cap_add`) | remove kernel capabilities the app never uses |
| `security_opt: [no-new-privileges:true]` | block setuid privilege escalation (also a daemon default) |
| `read_only: true` + `tmpfs`/named volumes | tamper-resistant root filesystem |
| `mem_limit` + `pids_limit` | limit the memory and processes one container can use |
| `healthcheck` | the deploy waits for health; surfaces crash-loops |
| never set `privileged: true`, never mount `/var/run/docker.sock` | both hand the host to the container |

#### The Compose settings a deploy accepts

The stack gate reads the stack as Docker Compose resolves it, with the services
of every profile, and refuses a setting that it does not know. It does so in
warn mode as well. For a rollback that a person runs, the gate sends an alert
instead, because that release has already run. The refusal names the service
and the setting. `python3 scripts/server-push check` makes the same check
before you push. It pulls no image. A user that it cannot read on your computer
is a warning, because the server decides.

| Settings of a service | How the gate judges them |
|---|---|
| `command`, `cpus`, `entrypoint`, `environment`, `expose`, `extra_hosts`, `hostname`, `image`, `init`, `labels`, `mem_limit`, `mem_reservation`, `pids_limit`, `profiles`, `read_only`, `restart`, `shm_size`, `stop_grace_period`, `stop_signal`, `tmpfs`, `working_dir` | Every value is accepted. `env_file` is accepted too, because Compose turns it into `environment`. |
| `cap_add`, `cap_drop`, `cgroup_parent`, `network_mode`, `oom_score_adj`, `security_opt`, `sysctls` | Refused when the value gives the container more privilege than it may have. For some, the inventory can have an exception (docs/08). |
| `user` | User and group must be plain numbers or names, for example `10001:10001` or `node`. A number has no sign and no leading zero. The root user is refused in enforce mode. In warn mode the server sends an alert (docs/08). A user name that stands for root in the image is judged like root, and so is a name that the server cannot look up in the image. |
| `depends_on`, `deploy`, `healthcheck`, `logging`, `networks`, `ports`, `pull_policy`, `volumes` | Only the parts below are accepted. |
| `cgroup`, `device_cgroup_rules`, `devices`, `group_add`, `ipc`, `oom_kill_disable`, `pid`, `privileged`, `userns_mode`, `uts`, `volumes_from` | Refused when the value reaches the host or another container. For `privileged`, `devices` and `device_cgroup_rules`, the inventory can have an exception (docs/08). |

- `deploy` holds `resources` with limits and reservations of memory, CPUs and
  processes, and nothing else.
- `logging` uses the driver `json-file`, `local`, `journald` or `none`.
- `networks` gives a service `aliases` and `ipv4_address`.
- `pull_policy` is `always`, `missing`, `if_not_present` or `never`.
- `volumes` has the type `volume`, `bind` or `tmpfs`, with `nocopy` for a
  volume and private propagation for a bind. A system directory, Docker's
  socket and Monitor's own folder are refused.
- Outside the services, the stack may hold `networks` and `volumes`. A network
  uses the `bridge` driver, and the one driver option it may set is
  `com.docker.network.bridge.enable_icc`. It has no IPv6. A volume uses the
  `local` driver, and its `driver_opts` may only bind a folder of the app.

Write every path in a Compose file out in full, with no variable, and relative
to the file. The files that `include`, `extends`, `env_file` and `label_file`
name must be in the app's own folder, `apps/<app>/`, and so must the `env_file`
and `project_directory` of an `include`. The source of a volume and its
`driver_opts` hold no variable either. The root `docker-compose.yml` may
include any file of the release. No part of a path may be a symbolic link, so
name the file or folder itself. The inventory cannot except a path.

A Compose file holds no YAML tag such as `!!binary` or `!override`, no YAML
directive and no control character.

The deploy reads its files again after the check, so no container may write to
them. A writable mount is refused when it is, or contains, a Compose file, a
`.env` file, a `.caddy` file or `deploy.sh`. Add `:ro` to the mount, or mount a
folder of the app that holds none of them. A writable mount is also refused
when it holds the source of another mount, so keep the two folders apart. Do
not let a container write to a script that `deploy.sh` calls.

When a setting is refused, remove it from the app's `docker-compose.yml`. For
`build`, publish the image and name it in `image`. For `configs` and `secrets`,
put the file in the app's folder and mount it read-only, or put the value in
the app's encrypted settings ("Where Secrets Live" below). Without
`container_name`, Compose names the container `deploy-<service>-1`, and other
containers reach it by the name of its service. An app rarely needs `ulimits`,
`dns` or `tty`, because Docker's defaults apply without them. Instead of
`platform`, publish the image for the server's processor. If the app cannot run
without the setting, open an issue in Machine's repository that names the
setting and the app.

The base `caddy` service and the bundled `auth` app already follow this pattern —
copy from them. Caddy is the one documented exception that keeps a single
capability (`NET_BIND_SERVICE`) so it can bind ports 80/443 as non-root.

**`apps/myapp/.env.example`** — commit this, listing every variable:
```bash
DATABASE_URL=
SECRET_KEY=
```

**`apps/myapp/myapp.caddy`** — routing snippet, uses `{$DOMAIN}` from server `.env`:
```
myapp.{$DOMAIN} {
    reverse_proxy myapp:3000
}
```

Then add one line to the root `docker-compose.yml`:
```yaml
include:
  - scaffold/docker/caddy.base.yml
  - .generated/caddy/networks.yml
  - apps/myapp/docker-compose.yml   # add this
```

and re-render the committed bundle:
```bash
bash scaffold/docker/render-caddy-routes.sh
git add .generated
```

The renderer regenerates `.generated/caddy/apps.caddy` (every app's routes —
Caddy mounts this file instead of the deploy repo, keeping `.env` and backup
secrets off the reverse proxy), `.generated/caddy/networks.yml` (the per-app
proxy networks; Caddy joins only those of apps with a `.caddy` snippet, so an app with no site keeps its network to itself), `.generated/caddy/route-access.tsv` (who can reach each
site, described below), `.generated/caddy/app-roles.tsv` (the roles and
paths of every app guarded by role, which the auth service reads as
`APP_ROLES_FILE`; docs/07 "Protecting an app") and
`.generated/caddy/member-readers.tsv` (the groups each app may read from the
gateway, described under "An app that reads group members" below). All five
are committed like lockfiles; CI fails if they drift from the
sources, and `audit-compose.yml` fails at runtime if two apps ever share a
proxy network.

### Two app changes at the same time

Two pull requests that each add or change an app both change the files under
`.generated/caddy/`, and usually the same place in the `include:` list of
`docker-compose.yml`, so the second to merge conflicts with the first. Never
merge the generated files by hand. Once the first pull request has merged,
rebase the second onto main. At each conflict, keep both apps' lines in
`docker-compose.yml`, take main's copy of the generated files, and render
them again from the combined sources:

```bash
git fetch origin
git rebase origin/main
# at a conflict: keep both apps' lines in docker-compose.yml, then
git checkout origin/main -- .generated/caddy
bash scaffold/docker/render-caddy-routes.sh
git add docker-compose.yml .generated
git rebase --continue
```

Git can also merge a generated file without a conflict and still leave it
wrong, so render once more after the rebase and commit anything that changed.
Adding each app's `include:` line in alphabetical order, rather than at the
end of the list, keeps two new lines apart and often avoids the conflict in
`docker-compose.yml` altogether.

The renderer also refuses a site that does not declare who may reach it.
Every site block must import a role guard (`role`, `role_gate`,
`role_gate_person`, `role_redir`, or `auth_gate_role` written out in a route) or use `forward_auth` to another
sign-in service, or carry a marker on a comment line just above its address
or inside the block:

```caddyfile
# scaffold-lint: public -- the feed checks its own token
sample-feed.{$DOMAIN} {
```

A forgotten gate on a new app therefore fails the render, and CI with it,
instead of reaching the server. The renderer refuses the older guards too
(`protected` and its forms, `auth_gate` and its variants, and the other
`*_gate` and `*_redir` snippets), naming the snippet, because the gateway no
longer accepts them. The markers and role guards are collected into
`.generated/caddy/route-access.tsv`, which the auth service shows to
administrators as a "who can reach what" table. Each row is `host`, a kind
(`roles` or `public`) and a value. The value of a `roles` row is the app and
the role its guard names.

A site that has a gate may still serve some paths without one: a public QR
view beside a gated editor, a webhook that checks its own signature, a
calendar feed that a calendar app fetches with a token in the URL. The renderer
requires each such path to be declared, so the table shows the open paths of
a gated site and not only its gate. Inside a site that has a guard, every
`handle`, `handle_path` or `route` block that serves something itself must
either be guarded or carry this marker. A `reverse_proxy`, `file_server` or
`respond` line serves, and so does an `import`, because a snippet can wrap a
proxy; only the role guards, the strip snippets and `error_pages` are known
to serve nothing. The same holds at the top level of the site. The marker is
written inside the block or on the comment line just above it (a named
matcher may sit between):

```caddyfile
	@public path / /Q/* /files/* /healthz /static/*
	handle @public {
		# scaffold-lint: open-path -- / /Q/* /files/* /healthz /static/*: the emergency view, read without signing in
		route {
			import strip_client_identity
			reverse_proxy sample-service:8000 {
				import strip_auth_cookie
			}
		}
	}
```

The marker is listed in `route-access.tsv` as a `public` row whose value is
the text after `--`, so it must name the paths, then a colon, then the reason.
A block counts as guarded when a guard import or `forward_auth` appears inside
it, inside a `route` block nested in it, or in an enclosing block; a guard in
a sibling `handle` block covers only that block. A guard import in an
enclosing block covers a nested `handle` or `handle_path` only when the guard
sits inside a `route` block or the nested block sits inside one, because
Caddy otherwise runs the nested block before the guard. A `forward_auth`,
which Caddy runs before any `handle`, covers the blocks nested beside it. A comment line never counts
as code, a `handle_errors` block is not a door, and a site without any guard
is governed by the `public` marker alone. A block that serves without a guard
and without the marker fails the render with the file and line of the block.

The renderer reads each snippet on its own, so it cannot tell whether a
snippet that a route imports is defined anywhere. Server CI therefore loads
the assembled routes in the pinned Caddy, with no network and no secrets,
and fails if Caddy would refuse them; an import of a snippet that no file
defines is the usual cause, such as `error_pages` without the site builder
or `role_gate_person` with an older gateway catalogue. A server
asks the same question before each deploy and refuses the release if Caddy
does (docs/15, "The Caddy check"). Run the check locally after
rendering, with Docker running:

```bash
bash scaffold/scripts/server/check-caddy-adapt.sh
```

### Connection reuse

Server CI also refuses a Caddy setting that costs the server its reused
connections, because the loss is silent: nothing errors, the server is simply
slower. The performance waterfall (`design-docs/research/perf-waterfall-2026-12.md`)
measured a fresh TLS connection for every request at three times the CPU of a
reused one, and an idle upstream pool of 8 against 32 requests in flight at 27%
less throughput. The check reads the committed `Caddyfile`, the rendered routes
and the global options that `run-caddy.sh` writes, and refuses upstream
keep-alive switched off or under 30 seconds, an idle pool or a connection cap
under 32, `versions 1.0`, a `Connection: close` header, a client idle timeout
under 30 seconds, `servers { protocols }` without `h2`, and `session_tickets`.
Caddy's defaults pass, and nothing here changes them. The 32 is what the
waterfall measured on the smallest server type, not a claim that it suits every
server, so a server that needs another value declares it, with the reason, in
a comment directly above the line:

```caddy
# scaffold-lint: pool-exception pool-idle-per-host -- a single-user tool with one request in flight
keepalive_idle_conns_per_host 4
```

The exception covers that one line, names a rule from the check's header, and
fails the check itself if it has no reason or excuses nothing. Run it locally
with `python3 scaffold/docker/check-caddy-pool.py .`.

### A pre-deploy check

An app whose image can check its own settings without serving can ask the
deploy to run that check before the deploy replaces its containers. Add the
label to the service in the app's compose file, with the arguments that the
image's entrypoint takes:

```yaml
services:
  myapp:
    labels:
      vps-scaffold.deploy.precheck: "-check-config"
```

When the deploy is about to replace the service, `vps-deploy` runs the check
in a one-off container of that service (`docker compose run --rm --no-deps -T
myapp -check-config`), with the new image and the settings, mounts and
volumes that the new container would have. The check runs after the app
hooks and before `docker compose up`, under the same heavy-operation lock as
the rest of the deploy, and it has 60 seconds to finish.

If the check exits 0, the deploy carries on as usual. If the check exits with
any other status, or does not finish in time, `vps-deploy` holds back every
service of that app. The running containers are not replaced and keep
serving, the rest of the stack is brought up without them, and one alert
names the app and gives the last lines of its check. Values from the
service's settings that look secret are shown as `[redacted]` in the alert.
The deploy then exits 4, which `auto-deploy` reads as a deploy that has
already sent its alert, and each result is recorded in
`/var/lib/vps-deploy/prechecks.jsonl`. To deploy a held app, correct its
settings in the server repo and push a new commit. The next deploy runs the
check again.

The label is read from the server repo only. The deploy never reads an
image's own labels, so the server, not the image, decides which apps are
checked. A check runs only when compose would replace the container: when the
image, the settings or the definition have changed, when a file the service
mounts has changed, or when the container is not running.

A check must only read. It runs with the service's real volumes, so a check
that writes to them changes live data before the deploy has decided anything.
A check must also work on its own, because the one-off container starts none
of the service's dependencies.

A copy declared in `backbar.yaml` needs no label for one check: the deploy
holds the copy back, in the same way, when a setting its `backbar.yaml` marks
`required` with no `default` is not among the settings the copy receives.
The alert names the copy and each missing setting, and no value. A setting
set to an empty value counts as set. To deploy the copy, set each named
setting with `scripts/set-app-secret.sh` and push a new commit.

Two cases go ahead unchecked, each with a warning in the deploy log. If the
image is older than its check, so that Go's flag parser answers `flag provided
but not defined` for the first argument, the deploy treats the service as if
it had no label. This lets a server add the label before its pinned image has
the check, and roll back past it. If a network the service is on has changed
its definition, the check cannot run without recreating that network under
the running container, so the deploy recreates the service as before.

The sign-in gateway carries `-check-config` in `apps/auth`, and a second
gateway such as `apps/auth-second` carries the same label, because it runs
the same image (docs/07, "A second gateway for another domain"). Another app
can adopt the label when its image has a command that loads the settings as
a start would, exits non-zero on a problem, and neither serves nor writes.

### Whether a failed deploy can go back

When a deploy's acceptance probes fail, the release tree rolls back to the
previous release (docs/15, "Automatic rollback"), unless going back could
harm the data.

On a server with `deploy_engine: deployd`, the engine finds that out from the
images and the data, and nobody declares it (docs/deploy-engine.md, "Updates
that change data"). It ignores the label below.

On a server that uses the shell engine, a label on each service decides:

```yaml
services:
  myapp:
    labels:
      vps-scaffold.deploy.migration: none
```

| Value | Meaning | When the probes fail after its image changed |
|---|---|---|
| `none` | the app never changes how its data is stored (it keeps no data, or only a cache it rebuilds) | rolled back |
| `compatible` | every release keeps its data readable by the release before it: a schema change is made in two steps, first adding, then removing in a later release | rolled back |
| `incompatible` | a release may write data the release before it cannot read | stays live, held, with an alert |
| (not set) | not known | stays live, held, with an alert that says how to declare it |

The label is set once on the service and holds for every release, so it
describes how the app is built, not one change. An app with migrations
declares `compatible` only when its releases follow the two-step rule and
the previous release has been run against the migrated data; otherwise
`incompatible`, or nothing. Machine writes `incompatible` itself for each copy
that it renders from `backbar.yaml` and for each image that `register-app.py`
registers, so on such a server their updates wait for a person.

A switch without downtime is complete for browsers. An HTTP/1.1 client
can, rarely, have a POST sent at the moment of the switch fail with no
answer (docs/deploy-engine.md, "Known limits"). If your app receives POSTs
from a non-browser sender, such as a webhook, a script or another server,
have that sender retry safely: give each request an idempotency key, or
make the app recognise a request it has already done.

### An update test

An app can prove that an update is safe with `apps/<app>/test-update.sh`. The
Compose Smoke job runs it from the repo root, with the whole git history, on
each pull request that changes the app. A new version of the app's image
merges without a person only when the app has this file (docs/12).

The test starts each version that a server could be running on new volumes,
moves to the pinned version, goes back, and checks the data each time. A
server may skip versions, so read the earlier ones from the last 90 days of
the Compose file's history. Theatre's `apps/ntfy/test-update.sh` is an example. An app that
declares `compatible` should have one. If an earlier version cannot read what
the pinned one wrote, the test must fail, whatever the label says.

The rule applies to the app's folder and not to each image in it. If the test
covers only the web image, a minor version of the app's Postgres image also
merges without a person. Test every image in the Compose file that has a
version, or add a rule to `renovate.json5` that keeps the others with a person.

A pull request that changes both an image's version and the test waits for a
person, and a test file with no command in it fails.

### Push to deploy for a first-party app

This procedure applies when Renovate manages the image in a hand-written
Compose file. For [a copy declared in backbar.yaml](#an-app-declared-in-backbaryaml),
the image pin belongs in the server's decisions.

With the runner and repository settings below, a push to the app's `main`
usually reaches the server in about fifteen minutes.

1. The app's CI publishes the image and starts a Renovate "servers pass" on
   the fleet's Renovate runner.
2. Renovate runs on the fleet's server repositories, which the runner's
   workflow lists, and updates the first-party digest pull request wherever
   the image is used.
3. When CI passes on that pull request, Renovate Automerge
   (`.github/workflows/renovate-automerge.yml`) merges it with this
   repository's own token and starts Deploy Ping, and the server deploys.

Renovate Automerge also merges the third-party digest and scaffold bumps
minutes after their checks pass, instead of at the next daily run. It merges
only what Renovate marked for automerge, so `renovate.json5` still decides.

Renovate Automerge merges a pull request only when every check in its
`REQUIRED_CHECKS` list has passed on the pull request's current head commit.
Each check must come from GitHub Actions and from the workflow file named
beside it: Static Checks and Compose Smoke from `ci.yml`. The on-box
vulnerability scan covers the images once they run, so no image scan gates
the merge. A required check that is missing, skipped, neutral, cancelled,
failed or still running holds the merge, as does a check that ran on an
older commit. Any other check on the commit must not have failed. The merge
names the head commit it checked, so GitHub refuses it if anything was
pushed in between. A pull request that is held stays open for Renovate's
daily run, or for a person.

Renovate itself never merges: `"automergeType": "pr-comment"` in
`renovate.json5` makes it comment on a green pull request instead, so
Renovate Automerge's named checks are the only way a Renovate pull request
merges. `check-server-files.sh` warns while a server's config lets Renovate
merge by itself.

Two things set this up, both once:

- **A server** is listed in the servers job's matrix in
  `uppertoe/renovate-runner`'s `renovate.yml` (one line), and its
  `renovate.json5` lists the app's image namespace in the first-party group.
  The list is the boundary: only those repositories get the servers job's
  token and its scaffold-bump command.
- **An app** holds the repository secret `RENOVATE_DISPATCH_TOKEN`, a
  fine-grained token with Actions read/write on the Renovate runner and
  nothing else (the runner's README describes it). Without it, new images
  wait for Renovate's daily run.

A static site built by the orchestrator does not use Renovate: its webhook
rebuilds the site on every push, as `docs/DEPLOYING.md` in
Block describes.

### An app that reads group members

Group membership is set in the gateway, and an app learns a signed-in
person's roles in it from `Remote-Roles` on each request. An app that must act
when nobody is signed in, such as a weekly email to a group, reads the group's
members from the gateway's members endpoint at the moment it needs them, and
keeps no copy.

For a `backbar.yaml` copy, Machine writes the marker from the directory grant
and supplies `GATEWAY_MEMBERS_URL`. The administrator provides the copy's
token as described in [A10.5](../spec/backbar-yaml/v1/README.md#a105-optional-extensions).

For an older `app.yaml` app, Circuit writes the groups the app reads in a
marker line in the app's snippet.

    # scaffold-members: <groups> -- <why>

The groups are separated by spaces or commas, and the text after ` -- ` is
for the app and for people reading the snippet. An app may carry several
marker lines, and the renderer takes every group they name. A group name
follows the gateway's grammar, `^[a-z0-9][a-z0-9_-]*$`: lower case letters,
digits, hyphens and underscores, starting with a letter or digit. The
renderer refuses any other name, a marker that names no group, and the base
roles `admin`, `user` and `guest` in any case.

The renderer then gives the app an internal network, `<app>_members`, which
only the gateway and that app join. On that network the gateway answers as
`auth-members`, so the app reaches `http://auth-members:8081` and no other
app can. Never put an app on `auth_proxy`, and never publish
port 8081. The compose audit accepts the gateway on each `*_members` network
and fails a second app on one.

The renderer also writes `.generated/caddy/member-readers.tsv`, one
`<app><TAB><group>` line for each group an app may read, and writes it with
its header alone when no app has a marker. The gateway reads it as its list
of readers once `apps/auth/docker-compose.yml` mounts it:

```yaml
    environment:
      - MEMBER_READERS_FILE=/etc/vps-auth/member-readers.tsv
    volumes:
      - ../../.generated/caddy/member-readers.tsv:/etc/vps-auth/member-readers.tsv:ro
```

An app whose sites belong to a second gateway (docs/07, "A second gateway
for another domain") reads from that gateway instead: its row is written to
`.generated/caddy/<gateway>/member-readers.tsv`, its members network joins
that gateway, which answers there as `auth-members` too, and its token goes
in that gateway's `.env`.

The only secret for each app is its token. Put it in `apps/auth/.env`:

    MEMBER_READER_TOKEN_<APP>=<openssl rand -hex 32>   # the app's name upper-cased, - as _

and the same token in `apps/<app>/.env`. Set the URL here only for the
older `app.yaml` case.

    GATEWAY_MEMBERS_URL=http://auth-members:8081
    GATEWAY_MEMBERS_TOKEN=<the same token>

The gateway still accepts `MEMBER_READERS=<app>=<group>,<group>` in
`apps/auth/.env` and takes the union of it and the file, but a server whose
apps carry the marker no longer needs it.

After deploying, `sudo docker exec deploy-<app>-1 /app -members <group>` on the
server shows what the app receives. The gateway's README ("Group members for apps") describes
the endpoint, and its access log lists each app's reads.

### A link between two apps

No app can reach another by default: each app's proxy network holds Caddy and
that app alone. When one app must call another directly, such as the Front
desk calling a club app's lifecycle listener, or a club app sending mail to
the Front desk's capture listener, the app that listens declares who may
reach it. Put a marker line in a comment in its `docker-compose.yml`, or in
its snippet:

    # scaffold-link-from: <caller> <port> <purpose> -- <why>

The caller is another enabled app's folder name, the port is the listener's,
from 1 to 65535, and the purpose is a short lower-case word. For the Front
desk (`apps/frontdesk`) and one club app (`apps/harbour`), the two links are
declared like this:

    # in apps/harbour/docker-compose.yml
    # scaffold-link-from: frontdesk 8081 lifecycle -- the Front desk calls the lifecycle listener
    # in apps/frontdesk/docker-compose.yml
    # scaffold-link-from: harbour 2525 mail -- harbour sends mail to the capture listener

The renderer gives each pair of apps with at least one link an internal
network of its own, `link_<a>_<b>` with the two names sorted by byte (the C collation),
in `.generated/caddy/app-links.yml`, which `networks.yml` includes. Only the
two web services (the services named after their folders) join it. Caddy
never joins it, and it has no route out of the host. The caller reaches the
listener by its service name, so the Front desk calls
`http://harbour:8081` and harbour sends mail to `frontdesk:2525`. The renderer
also writes `.generated/caddy/app-links.tsv`, one row for each declaration,
which the compose audit reads. A server with no marker renders exactly as
before.

Docker lets the two apps reach each other on any port of their network, in
both directions. The port and purpose are a record for the audit and for
people reading the repo. The guarantee is about who is on the network: two
apps, and nothing else. A listener that accepts connections without
credentials, such as the capture SMTP listener, is acceptable only because of
that guarantee.

The renderer refuses a marker that does not parse, a caller that is not an
enabled app, an app linking to itself, a gateway or Caddy as either party,
and a network name that would collide with another network: one the scaffold
renders for an app, one an app's own file defines, or another pair's (folder
names with underscores can render the same name). Before every deploy,
vps-deploy reads the markers again and checks the stack as compose resolves
it, through `render-egress.py --verify`; the server's CI makes the same check.
It refuses a `link_` network no marker declares, a link network that is not
internal or carries a `name:`, a link network joined by any service other
than its two web services (Caddy, a third app, or a worker or database of
either app), a service that borrows a linked web service's network with
`network_mode`, and an `app-links.tsv` that does not match the markers. The
compose audit (`--app-links`) fails a container on a link network that is not
declared for it, that holds anything but the two declared services, that
Caddy joins, or that is not internal.

### What an app may declare

An app built with Circuit carries a declaration in its image, as the
label `org.vps-app-kit.declaration`. The declaration records the app's data
class, the outside services and mail server it sends information to, its
roles, card roles and card pages, the groups whose members it reads, and the
paths it opens without a sign-in. Before each deploy, vps-deploy reads the
declaration of every image by digest, without running the image, and
compares it with what this server allows. On a server in the default
access mode, where `~/deploy` does the work itself rather than handing it to
vps-deploy, the deploy script runs the same check. The server CI makes the same
comparison on each pull request, so Renovate does not merge a digest that
fails it. The check is `scaffold/scripts/server/check-app-declarations.py`.

The server allows what its repo already records:

| What the image declares | What the server compares it with |
|---|---|
| Its data class | `provision_data_class` in `ansible/inventory.yml`, or the lower class in the app's `scaffold-data` marker |
| The hosts it sends information to, its mail server included | The app's `scaffold-egress` marker ("Outbound access" below) |
| Its card roles and card pages | The `scaffold-card-roles` and `scaffold-card-pages` markers in the app's snippet |
| Its roles, members groups and open paths | The `scaffold-roles`, `scaffold-members` and `scaffold-lint: open-path` markers in the app's snippet |

Two of these markers are the server owner's, and the kit never writes them.
Add them to the app's snippet, and keep them when you copy a newer snippet
from the app. The `scaffold-egress` marker grants the app its outside hosts;
"Outbound access" below gives its form and what the server does with it. The
`scaffold-data` marker keeps one app below the server's class, such as an
app that should hold personal information only, on a server set up for
health information:

    # scaffold-data: personal -- <why>

On a demonstration server, the server owner can state that one copy holds
only fictional records, such as the shared copy of a demonstration app whose
image declares personal information:

    # scaffold-data-fictional: personal -- <why>

The marker goes in the app's `.caddy` snippet; in a compose file it is refused,
because a compose file can hold the same text inside a value. The check
honours the statement only when `ansible/inventory.yml` records the
class `public` and sets `provision_demo_server: true`, or when the app stands
behind the one gateway that `provision_demo_gateway` names (docs/07, "A
demonstration gateway beside the standard one"). The marker takes
`personal` alone and needs the text after ` -- `, so it never admits health
information. The check prints the statement as an A line, "Data class: The
server owner states that this copy holds only fictional records: <why>",
with the class the image declares. A marker on any other server leaves the
image held back, and the refusal says why. Adding or changing the marker is a
widening change under the two-signature rule, so it needs the administrator's
signature. A copy declared in `backbar.yaml` cannot carry it, because its
snippet is rendered.

The `scaffold-data` marker takes `none`, `personal` or `health`, and a class
above the server's has no effect. Both markers need the text after ` -- `,
and check-server-files fails on a marker it cannot read.

vps-deploy holds an image back in these cases:

- The image was built while one of the app's hard-to-undo decisions was
  still marked `provisional: HARD:` in its source. The kit lists each such
  decision in the declaration, under `hard_unconfirmed`. No setting turns
  this off, because nobody with the authority has made the decision yet; the
  app's author confirms it, removes the marker and publishes a new image.
  register-app refuses such a handover in the first place ("An app built
  from vps-app-template"); this hold covers an image that reaches the server
  another way, such as a digest bump.
  The kit writes `hard_unconfirmed` on every declaration, as an empty list
  when nothing waits. A declaration without it comes from a kit release that
  could not list these decisions, so it counts as one that cannot be read,
  and the app's author moves the app to a newer kit. The refusal names the
  field and the oldest Circuit that writes it, which is also published in
  `scripts/server/declaration-requirements.json`. The app's CI reads that
  file (`kitlint all`), so an app on an older Circuit fails its own checks
  before it reaches a server.
- The image declares a data class above the server's, or above the app's
  `scaffold-data` marker.
- The app's snippet grants card roles or card pages that the image does not
  declare.
- The image sends information to a host that the app's `scaffold-egress`
  marker does not list, and `.scaffold-server.yml` sets
  `declarations_enforced: true`.
- A first-party image carries no declaration, and `.scaffold-server.yml` sets
  `image_signing_enforced: true`.
- The image's declaration cannot be read.
- The image is the sign-in gateway's demonstration build (the label
  `org.backbar.gateway.build=demo`), and `ansible/inventory.yml` does not
  mark the server as a demonstration server with
  `provision_demo_server: true` or name that gateway in
  `provision_demo_gateway`. The same applies the other way round: the
  standard build (`standard`) is held back on a server that is marked. The
  demonstration build is also held back on a server whose
  `provision_data_class` lines name anything but `public`, including lines
  that disagree, because a demonstration server holds no personal
  information. Any other value of the label is held
  back as unreadable. An image without the label is not checked. The check
  reads the inventory's YAML form, `provision_demo_server: true`; the
  host-line form, `provision_demo_server=true`, is not read, and the server
  then counts as not marked.

When an image is held back, the services that run it keep the containers
they had, the app's `deploy.sh` is skipped, and the rest of the deploy goes
ahead. If the deploy then fails its probes and is rolled back automatically,
the image stays held back, and the release being restored is checked as
well, so an image it pins that asks for more than the server allows is held
back too. If that check cannot run, the deploy is not rolled back: it stays
live, and automatic deploys skip its commit until a new one arrives. An image
held back is never started for its app's pre-deploy check. One alert names each app held back and the reason. If the new
declaration is intended, change the inventory or the app's markers and push,
and the deploy that follows brings the new image up. If it is not intended,
correct the app and publish a new image.

Anything else that differs is a warning, in the deploy log and in CI, and
holds nothing back. A new outside host is a warning while
`declarations_enforced` is false, and so is a first-party image with no
declaration while `image_signing_enforced` is false. Roles or members groups that the snippet does not list, open
paths that differ in either direction, and an image that names itself
differently from its folder are warnings too, because each of them fails
closed: a page or group that the server has not set up is refused, never
opened. Images built outside the kit, such as Postgres and Caddy, carry no declaration and
are only noted.

If the check cannot run at all, vps-deploy refuses the whole deploy with one
alert, and the running release does not change, as after a failed pull.

#### Outbound access

By default an app can open connections to any host on ports 443 and 587,
because the host firewall allows outbound traffic by port. A compromised app
could therefore send any data it holds to any server. Enforcing outbound
access closes that: an enforced app has no route out of the host, and
reaches only the hosts the server repo grants it, through the egress proxy.

For an app with a `backbar.yaml`, the server records each grant in
`backbar-decisions.yaml`. For email, set the relay once on the server's
host in the tracked inventory. For example, from the server repository run

    python3 scaffold/scripts/server/inventory-set.py ansible/inventory.yml mail_relay=smtp.example.org:587

Use the relay's DNS name. The default firewall permits port 587. Port 465
also needs an approved server firewall change. Render the copies and Caddy
routes again. Review the server change and the affected email grants
together. Each copy keeps its own sender and account settings. Leave the
relay out of the app's `outbound` list.

For an app without a `backbar.yaml`, grant its outside hosts in its snippet,
or in a comment in its `docker-compose.yml` if it has no site:

    # scaffold-egress: api.example.org email-smtp.ap-southeast-2.amazonaws.com:587 -- <why>

The declaration check reads these markers, and `# scaffold-data:`, from the same two places, so an app with no site is compared with what its image declares as any other app is.

The hosts are separated by spaces. A host is reached over HTTPS on 443
unless it carries `:587` or `:465`, which names the app's mail relay on that
port; an app may have one relay for each port. The grant is the server's
decision, and the server repo is the record of it: an image's declaration
asks for hosts, and the marker answers. Only the app's web service (the one
named after its folder) calls out, unless a second marker names other
services of the app that need the same hosts:

    # scaffold-egress-services: worker -- <why>

Then opt the app in:

    # scaffold-egress-enforce -- <why>

A new server starts with `egress_enforced: true` in `.scaffold-server.yml`,
so every app on it is enforced from the start. On a server set up before
that, once every app has been moved, add `egress_enforced: true` to
`.scaffold-server.yml`, and every app is enforced. An app that must keep its
outbound access carries a recorded exception instead:

    # scaffold-egress-open -- <why>

Older servers may have an exception for a notification service that
publishes a port for the host's alerts. For a copy declared in `backbar.yaml`,
the server can keep outbound access restricted and grant a local port in
`apps/<copy>/backbar-decisions.yaml`. For example, the decisions for
`apps/notices/` may include this grant.

```yaml
grants:
  loopback: { copy: notices, port: 18090, why: "The server sends alerts." }
```

Only one copy can have this grant. Choose an unused TCP port from 1024 to
65535. The copy's proxy forwards connections from `127.0.0.1:18090` to the
web service's fixed internal address and port. Programs on the host can
reach that service directly, outside the sign-in check. The grant gives
the app no additional outbound access. Before granting the port, enable
the release tree, signature verification and the [two-signature rule](15-release-tree.md).
The administrator signs the grant. The deploy stops the old copy before
starting its replacement. If the declaration check holds the web service
or its relay, both stay on the previous version. The new relay must never
forward notices to a different listener on an older copy. The relay
keeps its own configuration across restarts during a hold. When moving
the grant to another copy, retire the old proxy first, in a push of its own.

This needs [Docker 28 or later](https://docs.docker.com/engine/network/port-publishing/).
On older engines, other machines on the same network could reach a port
published on the host's loopback address.

The renderer does the rest, in `.generated/caddy/egress.yml`, which
`networks.yml` includes:

- Every network an enforced app's services join is made internal: its
  proxy network, its members network and the networks its own compose file
  defines. A service of the app that names no network joins
  `<app>_private`, an internal network of the app's own, instead of the
  project's shared default.
- Caddy joins a network of its own, `edge`, for the internet.
- Each of the app's services is labelled `vps-scaffold.egress=enforced`,
  which the compose audit checks against the running containers.
- An app with grants is given an egress proxy of its own, `egress-<app>`,
  and joins `<app>_egress`, an internal network it shares with that proxy
  alone, on a /28 from `10.231.0.0/16` (set `egress_subnet_pool` in
  `.scaffold-server.yml` if that range is in use on the server; the
  renderer refuses a pool that overlaps `10.200.0.0/16`, or the
  `docker_default_address_pools` the inventory sets in its place, from which
  Docker numbers every other network, docs/08 "Docker networks"). The proxy
  takes the second address of the /28. When the server grants a local
  port, the web service takes the third. Docker assigns addresses from
  the upper half of the subnet, keeping both fixed addresses free.
  The subnet is recorded in
  `.generated/caddy/egress-subnets.tsv` and stays the same while the app
  exists.
- Each granted host is written into the app's `/etc/hosts` as its proxy's
  address, so the app needs no proxy setting.

The renderer reads compose files line by line, and compose accepts forms it
does not follow. Before every deploy, vps-deploy therefore checks the
release, with the release's own scaffold, and refuses the deploy with one
alert when a check fails. These checks hold whether or not any app is
enforced:

- The committed `.generated/caddy` must equal a fresh render of the
  release's sources, because the checks below take it as their authority.
- Each app's file is resolved on its own, as compose reads it (with its
  `include:` and `extends:`), and each service must come from exactly one
  app's file. An app's file may not define a scaffold service (`caddy-init`,
  `egress-*`, `*-uid-init`), and may add only `volumes` and `environment` to
  `caddy`.
- No service may join another app's network, whether by its key or by a
  `name:`, or `egress_out` or `edge`; a gateway may join the members
  networks of its apps. No service may borrow another app's network, PID or
  IPC namespace (`service:<x>`), any container's (`container:<x>`) or the
  host's.
- Each egress proxy must equal the one the renderer wrote, exactly.
- An app's files reach no file outside `apps/<app>/`: every `env_file`,
  bind-mount source, `configs` or `secrets` file and `extends` file of its
  services lies under its own folder (a bind mount may also read the
  rendered `.generated/caddy`, read-only). No such path may carry a
  `${VARIABLE}`, and neither may an `include:` path; the filled-in stack is
  checked as well. No service takes another app's volumes with
  `volumes_from`, or any container's. What an app adds to Caddy is
  read-only mounts of its own named volumes or of paths under its own
  folder, and environment; Caddy faces the internet, and an app's snippet
  could otherwise serve anything Caddy can read.

For an enforced app, each of its services must also join internal networks
alone: not the project's default network, not a network given a `name:`, and
no `network_mode` other than `none`. Docker older than 26, whose resolver
still answers outside names on an internal network, is refused. The server's
CI makes the same checks, with `render-egress.py --verify`.

Each egress proxy is nginx's stream module, from the Docker official image
(`scaffold/docker/egress-proxy.yml`), configured from
`.generated/caddy/egress/<app>.conf`. There is one for each app so that no
proxy sits on two apps' networks: a granted name that resolved to a private
address could otherwise lead one app to another. The proxies share
`egress_out` for the internet, with traffic between containers switched off
on its bridge, and neither they nor Caddy route packets
(`net.ipv4.ip_forward=0`). Each holds about 2.5 MiB. HTTPS is passed through unopened and
routed by the name the app asks for in its TLS handshake (SNI), so the proxy
holds no keys and decrypts nothing. A name the app is not granted gets a
closed connection. Mail to a granted relay is forwarded as it comes. The
proxy's own outbound connections pass through the host firewall like any
container's, so it cannot reach the metadata address or the host's other
ports either. Each listener takes at most 128 connections at once. Each
connection is logged with the app's name, the name it asked for and the
address reached: `vps-app-logs egress-<app>`.

A grant opens a host, not an account on it. A mail relay forwards mail to
any recipient the app's credentials allow, so the relay's own settings (a
verified sender, sending limits) are what limit where mail goes. A host
shared by many customers, such as a cloud provider's storage or API
endpoint, reaches every customer's data that the app's credentials can
reach, and a CDN that still allows domain fronting can carry a request to
another site behind it. Grant such hosts only to an app that needs them,
and keep its credentials narrow.

The renderer refuses an enforced app that publishes a port on the host, or
that joins an external network, and names the app. Until `egress_enforced`
is true, each render lists the apps that are not yet enforced.

A kit app reaches its granted hosts through `backbar-dev/circuit/egress`, which
refuses a private address other than the proxy's, named in
`VPS_EGRESS_PROXY`. A kit app with grants needs Circuit v0.15.0 or later;
a kit app with no outside hosts can be enforced with any release.

**Moving an existing app.** Add the `scaffold-egress` marker with every host
the app calls, and render. Add
`scaffold-egress-enforce`, push, and watch the app's own log and
`vps-app-logs egress-<app>` through a working day: a host the app was not granted
shows as a failed connection in the app's log and never reaches the proxy's
log. Add the host to the marker if the app needs it. Once every app is
enforced or carries a recorded exception, set `egress_enforced: true`.

### A uid for each app

The kit's apps and the sign-in gateway run as uid 65532, the non-root user of
their base image. Without a user-namespace remap a container's uid is the
same uid on the host, so a process that escaped one of these containers
would hold the files of all of them (containment findings F3 and F4). The
renderer can give each app a uid of its own. Opt an app in with a marker in
its snippet, or in a comment in its `docker-compose.yml`:

    # scaffold-app-uid -- <why>

Once every app has been moved, set `app_uids: true` in
`.scaffold-server.yml`, and every app is given one. An app that must keep
the shared uid carries `# scaffold-app-uid-shared -- <why>` instead.

The renderer does the rest, in `.generated/caddy/app-users.yml`, which
`networks.yml` includes:

- The app is given the next free uid from 60578 to 61183, above every
  login account's uid and below the uids systemd gives its dynamic users
  (`app_uid_base` in `.scaffold-server.yml` moves the start). The uid is
  recorded in `.generated/caddy/app-uids.tsv` and is never given to another
  app, even after the app is removed.
- Each of the app's services that runs as 65532 runs as that uid instead,
  labelled `vps-scaffold.app=<app>`. Services that run as any other user,
  such as Postgres or a third-party image with a uid of its own, are left as
  they are.
- A one-shot `<app>-uid-init` container, with no network and only the
  `CHOWN` and `DAC_OVERRIDE` capabilities, as `caddy-init` has, gives the
  uid every file in the app's named volumes that it does not already own.
  The app's services start only after it succeeds. After the first run it
  finds nothing to change, and takes about a second.

The init changes owners as root, so the app's volumes must be its own plain
named volumes. The renderer refuses a moved app's volume that sets `name:`,
`external`, `driver` or `driver_opts`, any of which could point the change
at another app's volume or a host directory. Before every deploy, vps-deploy
checks the same thing in the stack as compose resolves it, with
`render-app-uids.py --verify`, and also refuses a volume that another app
mounts; the server's CI makes the same check, and the compose audit checks
that each such volume is mounted by its app alone.

The renderer moves only a service whose compose file sets `user: 65532` (or
`nonroot`). A service that leaves its user to the image is not moved, so on a
server where an app has a uid of its own, the deploy reads each pulled
image's user (a name is looked up in the image's own `/etc/passwd`) and
refuses a service that would run as another app's uid, or that runs as 65532
by its image's default in an app with a uid of its own: set `user:` in its
compose file. The rendered `app-services.tsv` lists each service the overlay
moves; the deploy check and the compose audit both read it, and refuse a
service that runs as an app's uid or carries its `vps-scaffold.app` label
without being listed there for that app.

Each render lists the apps that set the same uid in their compose files.
A host directory bind-mounted into an app is not changed: give it the app's
uid by hand, as `app-uids.tsv` lists it.

**Moving an existing app.** Add the marker, render, push, and check that the
app starts. The init container changes the owner of the app's existing
files on its first run, which is logged in the deploy output. To go back,
remove the marker; the files then belong to the app's uid and not to 65532,
so run the same init by hand with 65532 before the app starts.

### Static-asset caching (fingerprint to cache forever)

The renderer stamps every site with a static-asset cache rule, so an app gets
long-lived caching for free — it just has to serve **fingerprinted** asset URLs.
A fingerprinted URL changes whenever the bytes change, so the browser may cache
it for a year and never revalidate: no round-trip, and on a gated app (behind
a role guard) no repeat hit on the gateway check either — a warm
asset never touches the network. That is the fix for the slow-navigation feel of
a gated app whose CSS/JS/fonts are re-fetched (or 304-revalidated) on every page
load. Prefer this over making `/static` public: the assets stay behind the login
wall, and invalidation is exact (by content), not a time-based guess.

These fingerprint conventions are honoured — use whichever your stack emits:

| Convention | Example | Emitted by |
|---|---|---|
| content hash in the filename | `app.9f3a1c2b.css` | Vite, webpack, esbuild, Django `ManifestStaticFilesStorage` / WhiteNoise, Rails digests, Hugo `fingerprint` |
| Hugo's processed-image name | `photo_hu_9f3a1c2b4d5e6f70.webp` | Hugo image processing (`.Resize`, `.Process`); the hash covers the source bytes and the options |
| a `?v=` build tag on the URL | `coffee.css?v=9f3a1c2b` | hand-rolled cache-busting (a template helper that appends a per-file hash) |

Matching any of them, the renderer sets `Cache-Control: private, max-age=31536000,
immutable`. `private` (not `public`) keeps gated assets out of any shared/CDN
cache. The rules are scoped to static file extensions, so a *document* URL that
carries `?v=` is never frozen, and the header is set only if the app didn't set
its own `Cache-Control` — so an app can still override. An app that serves
**un-fingerprinted** assets matches neither rule and keeps its existing ETag
revalidation, so this is a no-op until the app opts in by fingerprinting.

## Memory on a 2 GB host and the 1 GB minimum

These boxes are small and their swap is encrypted, so a page faulted back in
costs a decrypt on a single vCPU. An app that sits idle between visitors gets
its working set evicted and the next visitor waits seconds for it — measured
on a production server, a first request took 3.9 s with the process mostly in swap
and 18 ms once resident. `vm.swappiness` is therefore 10 rather than the
distro's 60, so the kernel reclaims page cache (cheap to re-read) before it
pages out anonymous memory.

### Swap: zram first, the encrypted file as overflow

The host has two swap devices, and the kernel fills the one with the higher
priority before it touches the other:

| Device | Priority | What it is | Cost of a page |
|---|---|---|---|
| `/dev/zram0` | 100 (`host_swap_zram_priority`) | compressed pages held in RAM; half of RAM capped at 2 GB (`host_swap_zram_size: auto`), zstd | microseconds of CPU, no I/O, nothing leaves RAM |
| `/dev/mapper/cryptswap` | 10 (`host_swapfile_priority`) | the random-key dm-crypt mapping over `/swapfile` on the root filesystem | a loop device, a decrypt and a disk write on one vCPU |

The file is kept as overflow because zram's capacity is the uncompressed size
and its RAM cost when full is a third to a half of that; a workload that
genuinely exceeds RAM still needs somewhere to go, and a 4 GB file that is
rarely reached is cheaper than an OOM kill. With zram in front, a
burst of swapping stays in RAM. Encryption at rest is unaffected: zram never writes anywhere, and the
file is still re-keyed every boot.

`vm.swappiness` stays at 10. It decides how readily anonymous memory is
evicted at all, not which device receives it, and an idle app's working set
faulted back from zram is still a wait for the next visitor, so the no-swap
slice below remains the real protection for the user-facing tier. A higher
value would push the batch and data tiers into zram sooner and spend the
single vCPU on compression nobody is waiting on. earlyoom keeps `-m 5 -s 10`:
its percentages are of `SwapTotal`, which now includes the zram device, so it
still acts only when both memory and swap are nearly exhausted; the memory
tiers below are what bound the estate's swap use in practice.

Check it with `swapon --show` (both devices, zram with the higher priority)
and `zramctl` (algorithm, data and compressed sizes). The size and algorithm
are set in `/etc/systemd/zram-generator.conf`, which `systemd-zram-generator`
turns into `dev-zram0.swap`; a change there takes effect at the next boot
because the role never swaps a live device off.

### Memory tiers: every container in a slice

The Docker role installs five systemd slices. Three tiers share the RAM
limit of `vps.slice` (`MemoryMax`). Batch and data also share its swap
allowance (`MemorySwapMax`). The fifth slice gives Caddy and the auth
gateway CPU priority within the no-swap tier. Both count towards that
tier's memory use.

| Slice | 1 GB host (955 MiB detected) | 2 GB host (1967 MiB detected) | What the limit covers |
|---|---|---|---|
| `vps.slice` | 777 MiB RAM, 497 MiB swap | 1600 MiB RAM, 1024 MiB swap | All three tiers together (`docker_slice_memory_max` and `docker_slice_swap_max`) |
| `vps-noswap.slice` | 534 MiB | 1100 MiB | Services a visitor waits on (`docker_noswap_memory_max`). `MemorySwapMax=0` applies throughout the tier. |
| `vps-noswap-front.slice` | Inherits the no-swap limit | Inherits the no-swap limit | Caddy and the auth gateway |
| `vps-batch.slice` | 340 MiB | 700 MiB | Background jobs such as site builds (`docker_batch_memory_max`) |
| `vps-data.slice` | 437 MiB | 900 MiB | Databases, caches and apps excepted from the no-swap tier (`docker_data_memory_max`) |

The [smallest supported server](03-provisioning-a-server.md) has 1 GB of
RAM. Use the memory Ansible detects on your host. Below 1800 MiB the role
multiplies the 2 GB limits by `ansible_facts.memtotal_mb / 1967` and rounds
to the nearest MiB, with a minimum of 32 MiB. At 1800 MiB and above the
2 GB limits apply unchanged. A fixed setting such as
`docker_noswap_memory_max: 1200M` overrides scaling for that limit alone.

fail2ban, unattended-upgrades and `deploy-trigger.service` run with
`OOMScoreAdjust=-900` (`host_oom_protect_score`), below Caddy's and the
gateway's -800, so when memory runs out the kernel chooses an app container
first. sshd is left at OpenSSH's own setting, and the units that run deploy hooks
are left alone because their children would inherit the value.

On a host with less than 1800 MiB, the deploy reads `MemTotal` from
`/proc/meminfo` and gives Caddy 40% of that memory, rounded down to whole MiB,
with a floor of 256 MiB and a ceiling of 384 MiB. For example, 955 MiB gives
Caddy 382 MiB. The host applies the limit as its final Compose override while
checking and starting the release. A plain Compose run uses the base limit
of 256 MiB. A host with 1800 MiB or more keeps its existing Compose model.

On smaller hosts `run-caddy.sh` sets `GOMEMLIMIT` to 75% of Caddy's container
limit and caps requests in flight to the gateway at 48 per CPU, up to a
quarter of the container limit in MiB. Caddy answers excess requests with a
503. A 2 GB host keeps its existing Caddy configuration.

The benchmark used a 1 GB, one-vCPU host and a manually set 384 MiB limit.
With only the gateway capped, at 600 offered iterations/s, 90.8% of
iterations ended in HTTP 200 (p95 405 ms) and 9.2% in HTTP 503 (p95 196 ms).
At 800 offered iterations/s, 67.55% ended in HTTP 200 (p95 677 ms) and
32.45% in HTTP 503 (p95 344 ms).
Both steps had zero timeouts, dropped iterations and OOM kills. The first
recovery probe returned 200 in 19 ms, and all 90 returned 200 within 27 ms.
Measurements for two or more vCPUs are pending.

**Every long-running container must name one of the three tiers in
`cgroup_parent`.** A container that names none lands in `system.slice` beside
dockerd and sshd, beneath no collective cap, and its `mem_limit` is then the
only thing between a database vacuum and the host. The compose audit reports
that as `memory_tier` (WARN) for every container except one-shot init
containers; except it in `audit_compose_exceptions` only with a reason.

A limit reserves no memory. On the 955 MiB host, two services each using
256 MiB in the no-swap tier would leave just 22 MiB of that tier for Caddy,
the gateway and every other web service. Measure the combined peak while
the apps work together. Adding their `mem_limit` values alone cannot tell
you whether another app will fit.

The parent limit leaves 178 MiB outside the slices on the smaller host and
367 MiB on the larger one. Docker, the journal, auditing, backups and site
plays also need RAM. On the 1967 MiB host the hourly backup peaked at
125 MiB. Batch and data used about 115 MiB and 200 MiB at rest. With the
no-swap tier full, those two tiers share up to 500 MiB of RAM on that host.

The three tier limits deliberately total more than the parent limit. A
busy tier can use more while the others are quiet. On the larger host the
tiers total 2700 MiB. The parent allows 1600 MiB of RAM and 1024 MiB of
swap. The swap allowance is close to the 983 MiB zram device on that host.
Review all five limits together. If the kernel cannot reclaim enough
memory within a limit, it can kill a process in that group.

### CPU priority

The same slices set the order in which work gets the vCPU when more than one
thing wants it. A weight reserves nothing: when the vCPU is idle, any job may
use all of it.

| Slice | `CPUWeight` | Variable | What it ranks |
|---|---|---|---|
| `vps-noswap-front.slice` | 400 | `docker_front_cpu_weight` | Caddy and the auth gateway, ahead of the apps in `vps-noswap.slice` (100) |
| `vps-batch.slice` | 50 | `docker_batch_cpu_weight` | site builds and allocation runs, behind the other tiers (100) |
| `background.slice` | 20 | `common_background_cpu_weight` | backups, AIDE, unattended upgrades, log export and the other timers, behind the containers in `vps.slice` (100) |

Weights compare siblings only, so Caddy and the gateway rank ahead of the
apps in the no-swap tier but compete with the data tier as a whole, at 100
each; the databases there answer the apps' own queries, so they are not
ranked lower. A unit's own `CPUWeight` ranks it against the
other units in its slice, so a host job ranks below the apps only by sitting
in `background.slice`, which is at the top level beside `vps.slice`. Put a new
scheduled host job there with `Slice=background.slice`. Put nothing but Caddy
and the gateway in `vps-noswap-front.slice`: an app placed there would jump
the queue ahead of every other app.

**Anything Caddy can reach belongs in the no-swap slice.** By definition it is
something a person waits on, and the compose audit asserts it — a
Caddy-reachable app container outside that slice is a WARN (`web_no_swap`):

    cgroup_parent: vps-noswap.slice
    mem_limit: 256m

Caddy itself is already in it (`docker/caddy.base.yml`), since every request
including the `forward_auth` subrequest passes through it. A database or
cache belongs in `vps-data.slice`, and an app excepted from `web_no_swap`
belongs there too rather than nowhere.

These hosts are 1–2 GB, so pinning *everything* is not always affordable: a
container that cannot swap is OOM-killed rather than borrowing, and the pinned
set has to fit in RAM alongside the hourly backup and any build. Where a host
cannot afford it — or where nobody would notice the delay — record the
exception with its reason instead of leaving the omission silent:

    # ansible/audit-exceptions.yml
    audit_compose_exceptions:
      deploy-sample-worker-1: [web_no_swap]   # no real traffic yet; absorbs pressure

Check the enforcement, never the intent (see below), and check *every host
running the app*: the compose files are per-repo, so fixing one sibling leaves
the other slow.

Not `memswap_limit`. Docker records that field and the systemd cgroup driver
does not apply it (seen on 29.8.1): the scope ends up `MemorySwapMax=infinity`
and the container swaps anyway, while `docker inspect` reports `MemorySwap ==
Memory` and looks correct. The slice works because cgroup v2 enforces the
smallest limit along the path, so `memory.swap.max=0` on the parent governs
everything beneath it.

Check which slice contains each running service. Read both the parent and
the no-swap tier, even if the container's own scope allows swap.

    systemd-cgls --no-pager -u vps.slice
    systemctl show vps.slice vps-noswap.slice -p Id -p MemoryMax -p MemorySwapMax -p MemoryCurrent -p MemorySwapCurrent
    cat /sys/fs/cgroup/vps.slice/memory.peak
    cat /sys/fs/cgroup/vps.slice/vps-noswap.slice/memory.peak

Each `memory.peak` gives the highest usage in bytes since that cgroup was
created. The parent includes its children. Compare each peak with its own
limit. Check individual containers with `docker stats` before moving a
service into the no-swap tier.

Worth knowing when reading those numbers: a Python worker using a forked pool
costs a full interpreter per process. `celery worker -B --concurrency=1` is
three processes (main, forked child, beat), not one; `--pool=solo` makes it
two, which on a 2 GB host is worth roughly 90 MB.

## Gitignore conventions

```gitignore
.env              # server secrets
apps/**/.env      # app secrets — .env.example IS committed
ansible/hosts     # contains server IP
docker-compose.override.yml
```

## Where Secrets Live

Where secrets live depends on whether the server has adopted SOPS
([13-secrets.md](13-secrets.md)).

- On a SOPS server, every secret is an age-encrypted file in the repo:
  `secrets/.env.sops` becomes `.env`, `secrets/apps/<app>/.env.sops` becomes
  `apps/<app>/.env`, and `secrets/backup/` holds the restic configuration.
  Change a secret with `bash scripts/set-app-secret.sh <app> <KEY>` on your
  laptop (`--root <KEY>` for the root `.env`, `--backup-config <KEY>` for the
  shared restic settings) ([16-working-on-a-server.md](16-working-on-a-server.md)), commit it
  signed and push; the next deploy, including the automatic one,
  renders the `.env` files on the box, and any edit made on the box is
  overwritten. Under the release tree there is no writable checkout at all.
  The renderer also installs `secrets/backup/` into `/etc/restic/`, so the
  backup playbook is not needed for a change to the restic configuration.

- On a server that has not adopted SOPS, the runtime secrets (`.env` and
  `apps/*/.env`) are edited in `/opt/deploy` on the box, because Compose
  reads them from the deployed checkout, and the backup secrets
  (`backup/config.env`, `backup/services/*.env`) are edited in the server
  repo on your laptop and reach `/etc/restic/` through the backup playbook.

The deploy helper enforces the same split on every run: the `.env` set above
is locked to mode 600, and everything else containers consume from the
checkout (`apps/`, `scaffold/`, `.generated/`, `Caddyfile`) is normalised to
world-readable. The second half matters because containers run as dedicated
non-root uids: a file created under the host's hardened umask is otherwise
unreadable inside any container whose uid differs from the deploy user's, and
which files those are depends on who created them, not on what is in git. Put
secrets ONLY in the `.env` set — any other file in the checkout must be
assumed readable by every container that mounts it.

## Provisioning

See [03-provisioning-a-server.md](03-provisioning-a-server.md) for the full
walkthrough. The short version from the server repo root:

```bash
bash scripts/setup.sh                    # until every step is done
scripts/provision.sh --dry-run myserver  # every stage previewed, every failed gate listed
scripts/provision.sh myserver
```

## Local development

```bash
cp docker-compose.override.yml.example docker-compose.override.yml
docker compose up -d
docker compose exec caddy caddy trust --address unix//run/caddy-admin/admin.sock   # once per machine
```

## Optional: in-browser editing of static sites

Servers that let editors change a Git-backed site in the browser run the Decap
commit broker from [uppertoe/cms-auth](https://github.com/uppertoe/cms-auth)
as `apps/cms-auth`, set up from that repository's instructions
(`backbar-dev/theatre` carries a ready copy).
