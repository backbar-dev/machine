# Adding an existing image

If the image comes with `backbar.yaml`, follow
[An app declared in backbar.yaml](04-server-repo.md#an-app-declared-in-backbaryaml)
even if the author built the image outside Backbar. For `handover.json`,
follow [An older JSON handover](04-server-repo.md#an-older-json-handover).

If the app already runs on this server, use its existing installation
method. The same image and path inside the container can point to a
different volume when you switch methods. Check that the backup covers the
volume mounted by the running app. To switch methods, move and verify the
data before starting the new container. After a restore, check that you can
still use data you saved before the backup.

This guide covers a container image supplied on its own, such as Uptime Kuma
or Gitea. The server owner or an assistant writes a short `handover.yaml`.
`register-app.py` checks the handover and writes the app's folder with the
CIS Docker §5 block filled in. The route renderer, the Compose audit and
the deploy treat the app like any other.

## Try the Uptime Kuma example on your computer

Use Python 3 and PyYAML in the [Machine](https://github.com/backbar-dev/machine)
repository. The preview writes five files in a new temporary folder.
You can inspect them without Docker or a server.

```bash
example=scripts/tests/fixtures/handover-uptime-kuma.yaml
preview=$(mktemp -d) &&
  mkdir "$preview/apps" &&
  python3 scripts/server/register-app.py --root "$preview" "$example"
```

Look for `wrote apps/uptime-kuma/`. Skip the deployment steps in the
output for this preview. In the same terminal, check the volume name.

```bash
app="$preview/apps/uptime-kuma"
grep -E 'source:|target:' "$app/docker-compose.yml"
grep '^BACKUP_PATHS=' "$app/backup.env.example"
```

Look for `uptime-kuma_data` as the source and `/app/data` as the target.
The same volume name should follow `deploy_` in `BACKUP_PATHS`. The
prefix comes from the Compose project name. Check the mounted volume
on the server before using that path.

For another image, review its own startup command, writable folders and
access rules. The public paths below belong to Uptime Kuma.

## The handover file

Write the file anywhere outside `apps/`, such as the root of the server repo,
and keep it out of the commit; the folder that `register-app.py` writes is the
record. From the server repo:

```bash
python3 scaffold/scripts/server/register-app.py --check handover.yaml
python3 scaffold/scripts/server/register-app.py handover.yaml
```

`register-app.py` reads a handover file ending in `.yaml` or `.yml` as an
image handover. The script expects the Gas `handover.json` format for
other file names. The scaffold's `requirements.txt` includes PyYAML for
the image handover.

This is the worked example, Uptime Kuma, as
`scripts/tests/fixtures/handover-uptime-kuma.yaml` holds it:

```yaml
handover: 1
app: uptime-kuma
label: Uptime Kuma
repository: https://github.com/louislam/uptime-kuma
image: louislam/uptime-kuma:1.23.16@sha256:431fee3be822b04861cf0e35daf4beef6b7cb37391c5f26c3ad6e12ce280fe18
host: status.{$DOMAIN}
port: 3001
user: "10050:10050"
# The image's entrypoint chowns /app/data and then drops to PUID with
# setpriv, and neither works without root. dumb-init alone starts the app.
entrypoint: [/usr/bin/dumb-init, --]
command: [node, server/server.js]
health:
  test: [CMD, extra/healthcheck]
  start_period: 180s
writable:
  - path: /app/data
    as: data
    volume: data
  - path: /tmp
    as: tmpfs
    size: 64m
memory: 256m
pids: 128
data_class: none
guard:
  site: user
  paths:
    - match: /api/push/*
      public: monitors post their heartbeat with a token in the address
    - match: /status/* /api/status-page/* /assets/* /upload/* /icon.svg /favicon.ico
      public: the public status pages and the files they load
roles:
  user: the on-call team
outbound:
  any: true
  reason: the monitors check outside hosts the owner adds at any time
environment:
  UPTIME_KUMA_DISABLE_FRAME_SAMEORIGIN: "false"
settings:
  required: []
  optional: []
accounts: []
notes:
  - The first person to open the site creates the Uptime Kuma administrator account.
```

Each field is described below. Every field is required unless it is marked
optional, and a field the script does not know is refused, so a misspelt
name never goes unnoticed. A number is written in plain decimal, and the
file uses no YAML anchors, aliases or tags.

| Field | What it holds |
|---|---|
| `handover` | `1`, the version of this format. |
| `app` | The app's name identifies the folder, the web service and the gateway's app. Start with a lower-case letter and use up to 63 lower-case letters, digits and single hyphens. End with a letter or digit. Check the [names reserved for the platform](../spec/backbar-yaml/v1/README.md#a26-names-hosts-sizes-and-durations). |
| `label` | The name people see on the gateway's admin pages. |
| `repository` | Optional. The `https://` address of the image's source, for the person reviewing the folder. |
| `image` | The image with its tag and its digest, `name:tag@sha256:<64 hex>`. The tag lets Renovate propose each new digest. |
| `host` | The site's address, `<subdomain>.{$DOMAIN}`. The subdomain `auth` belongs to the gateway, and another app's site cannot be taken. |
| `port` | The port the app listens on inside the container, from 1024 to 65535. |
| `user` | The uid and gid the app runs as, in quotes: `"10050:10050"`. The two numbers are the same, from 10000 to 59999, and no other app in the repo may use the uid. |
| `entrypoint`, `command` | Optional. Lists of strings that replace the image's own, usually to skip an entrypoint that needs root. A `$` is written as it should reach the container. |
| `health` | The health check: `test` as a list starting `CMD` or `CMD-SHELL`, and optionally `start_period`, `interval`, `timeout` (each such as `30s` or `2m`) and `retries`. |
| `writable` | Every path the app writes, each with `as`: `data` (a named volume that is backed up), `cache` (a named volume that is not) or `tmpfs` (memory, emptied at each start). A volume names itself with `volume`, and a tmpfs may give a `size` such as `64m`. Optional when the app writes nothing. |
| `memory`, `pids` | The memory ceiling (such as `256m` or `1g`) and the process limit. |
| `tier` | Optional. `noswap` (the default, for an app a person waits on), `batch` or `data`; docs/04 "Memory tiers" describes each. |
| `data_class` | `none`, `personal` or `health`: the most sensitive information the app will hold on this server. |
| `guard` | Who may reach the site, below. |
| `roles` | Who should hold each role the guard names, below. |
| `outbound` | The outside hosts the app sends to, below. |
| `environment` | Optional. Fixed settings that are not secret, written into the compose file, each value in quotes. `${DOMAIN}` is the only substitution allowed, and `$$` writes a literal `$`. |
| `settings` | The setting names the app reads from its `.env`, as `required` and `optional` lists. Each is set with `set-app-secret.sh`. |
| `accounts` | The outside accounts the app uses, each with `provider`, `purpose` and the `settings` that hold its credentials, as in a Gas handover. |
| `notes` | Optional. Lines that the script prints for the person registering the app. |

### Who may reach the site

`guard.site` is the role every path needs by default, or `public`. A public
site needs `guard.reason`, which says why anyone may read it. `guard.paths`
is optional, and lists the paths that differ from the site, matched in the
order written and before the site's own rule. Each entry gives one or more
Caddy path patterns in `match`, separated by spaces, and either `role` (the
role the paths need) or `public` (why they are open without a sign-in).

```yaml
guard:
  site: user
  paths:
    - match: /admin /admin/*
      role: admin
    - match: /hooks/*
      public: the webhook checks its own signature
```

Every role that the guard names is listed under `roles`, with who should hold
it. The role `user` takes one line. Any other role also needs a label for the
gateway's admin pages:

```yaml
roles:
  user: everyone in the department
  admin:
    label: Administrator
    who: the two consultants who run the rota
```

A role guard admits only a person who holds the role, so the image needs no
sign-in of its own. Most off-the-shelf apps still keep their own accounts
inside, as Uptime Kuma does, and the gate then sits in front of them.

### Outbound access

`outbound` lists the hosts the app sends information to, with the reason:

```yaml
outbound:
  hosts: [api.pushover.net, email-smtp.ap-southeast-2.amazonaws.com:587]
  reason: alerts by Pushover and email
```

An app that sends nothing outside writes `outbound: {hosts: []}`. An app that
must reach hosts nobody can list in advance, such as a monitor, writes `any:
true` with the reason. The script writes these as the `scaffold-egress` or
`scaffold-egress-open` marker in the app's snippet, ready for outbound access
to be enforced (docs/04 "Outbound access").

### What the script writes

`apps/<app>/docker-compose.yml` holds the web service with the whole CIS §5
block: the `user`, `cap_drop: [ALL]`, `no-new-privileges`, a read-only root
with a tmpfs or named volume for each writable path, the memory tier, the
memory and process limits and the health check. It
publishes no port. When the app has a named volume, a one-shot
`<app>--init` service runs first: a pinned busybox with no network and only
the `CHOWN` and `DAC_OVERRIDE` capabilities, which gives each volume to the
app's uid when it is not already the owner. A fresh named volume is owned by
root, or by whoever owns the path in the image, so a non-root app could not
otherwise write to it.

`apps/<app>/<app>.caddy` holds the site with its guard, the
`scaffold-app-label` marker the gateway reads (and `scaffold-roles` for any
role other than `user`), the
`scaffold-data` marker from `data_class`, and the outbound marker. Each
public path carries its `scaffold-lint: open-path` marker and strips the
client's identity headers.

`apps/<app>/.env.example` lists the settings, `apps/<app>/accounts.yaml`
records the accounts (docs/25-handover.md), and `apps/<app>/backup.env.example`
is written when the app has a `data` volume, with `BACKUP_PATHS` naming it.

### What the script refuses

The script refuses a handover that cannot be made to meet the rules, says why,
and names the fix. It writes nothing when it refuses. The refusals include an
image without a tag or a digest, a uid of root, of the deploy account or of
another app, a port below 1024, a missing health check or one that is
switched off, a writable path at a system directory, a guard role that
`roles` does not answer, a brace or a line break in any text that becomes a
snippet comment, a secret-looking name under `environment`, a handover file
kept inside `apps/`, and an existing `apps/<app>/` unless `--force` is
given. Any field that the format does not
have is refused too, so a published port, a capability or a privileged
container cannot be asked for.

## Making an image meet the rules

An off-the-shelf image is usually built to run as root with a writable root
filesystem. Each rule below shows how to find what the image needs and how to
satisfy it without weakening the rule. Work through the rules on a laptop with
Docker before writing the handover, then confirm the result on the drill box.

### Find what the image does by default

From the Machine folder, read the full image name and digest from the
example. Docker needs a local copy of the image to inspect. For another
image, set `IMG` to its own pinned reference.

```bash
IMG=$(sed -n 's/^image: //p' scripts/tests/fixtures/handover-uptime-kuma.yaml)
docker image inspect "$IMG" --format '{{json .Config}}' | python3 -m json.tool
```

The output gives the image's `User` (empty means root), `Entrypoint`, `Cmd`,
`ExposedPorts`, `Volumes` and `Healthcheck`. Read the entrypoint script as
well, because it often does the work that needs root:

```bash
docker run --rm --entrypoint cat "$IMG" extra/entrypoint.sh
```

### Run as a uid of the app's own

Choose an unused uid from 10000 to 59999 and use it for both numbers. Never
use 1000, which is the deploy account on the host, or 65532, which the kit's
apps and the gateway share. Then deal with whatever in the image expects
root.

- **An entrypoint that chowns and then drops to another user.** Uptime Kuma's
  entrypoint runs `chown -R` on `/app/data` and then `setpriv --reuid`; other
  images use `gosu`, `su-exec` or `s6-setuidgid`. Without root both steps
  fail. Skip the script by giving the image's real start command, which the
  script ends with (`exec … "$@"`):

  ```yaml
  entrypoint: [/usr/bin/dumb-init, --]
  command: [node, server/server.js]
  ```

  The `<app>--init` service does the chown instead, before the app starts.

- **An image that reads `PUID` and `PGID`.** Set `user:` and leave those
  settings out; an image that insists on them at start-up needs its
  entrypoint skipped as above.

- **An image with a named user already** (Gitea's rootless image runs as
  `git`, uid 1000). Set `user:` to a number of the app's own all the same,
  because the image's uid may be one the host uses.

- **An image that looks itself up in `/etc/passwd`** and fails with "no such
  user" or "I have no name!". Most apps only need `HOME`, which you can set
  under `environment` to a writable path. When the app truly needs a passwd
  entry, a small wrapper image is the fix (below).

### A read-only root, with each writable path declared

Start with the folders in the app’s instructions. For Uptime Kuma,
keep `/app/data` on a data volume. The [volume initialiser](#what-the-script-writes)
gives the app permission to write there before it starts.

To try the example on a disposable Linux machine, use the same Python
tools with Docker and Compose. From the Machine folder, run the optional
[startup test](../scripts/tests/test-register-app-image.sh).

```bash
BYO_LIVE=1 bash scripts/tests/test-register-app-image.sh
```

The test can download images. It checks that Uptime Kuma runs as user
`10050` on a read-only root and reports healthy. Port 3001 stays internal.
The last line should say `All register-app image checks passed.` The
cleanup step removes the temporary project and its test volumes.

For the browser check, ask the operator to open `status.<domain>` through
the gateway after installation. After a restart or restore, the operator
should sign in to the same Uptime Kuma account and reopen a record saved
before the backup.

For another image, exercise a disposable test copy with fictional data.
After saving a record, run `docker diff CONTAINER` with the test
container’s name. [Docker lists](https://docs.docker.com/reference/cli/docker/container/diff/)
additions (`A`), changes (`C`) and deletions (`D`) in the container’s
writable layer. Check the [mounted volumes](https://docs.docker.com/engine/storage/volumes/)
separately. Classify each writable folder in the handover.

- Use `as: data` for the database, uploads and other records to keep.
- Use `as: cache` for files the app can rebuild, such as thumbnails.
- Use `as: tmpfs` for temporary files, such as a PID file or a socket.

Then run it again with `--read-only`, a `--tmpfs` for each tmpfs path and a
volume for each of the others, and watch the log for "read-only file system"
or "permission denied". Each one names a path you missed.

- **An image that needs a writable `/tmp` or a cache.** Most runtimes write
  to `/tmp` (Python, Node and the JVM all do), so list `/tmp` as a tmpfs with a
  size. A cache under the app's home, such as `~/.cache` or `~/.npm`, is a
  tmpfs when it is small and rebuilt each start, or `as: cache` when filling
  it is slow.

- **An app that writes a log file beside its code.** Point the log at
  standard output through its setting (Planka takes `LOG_FILE=/dev/null`,
  and journald keeps standard output), rather than making the code
  directory writable.

- **An app that writes its own configuration on first run**, as Gitea's
  installer writes `app.ini`. Give the configuration directory a `data`
  volume, so that what the installer writes survives a restart and is backed
  up.

### A health check

The deploy waits for the health check, and the audit fails a container
without one. Use the image's own check when it has one (`Healthcheck` in the
inspect output), as Uptime Kuma's `extra/healthcheck` binary is. Otherwise
use whatever the image already carries; never add a tool for it.

- A binary with a health subcommand, as the kit's apps have:
  `test: [CMD, /app, -healthcheck]`.
- `curl` or `wget`, when the image has them:
  `test: [CMD, wget, -qO-, http://127.0.0.1:8080/healthz]`.
- Node, when the image is a Node app:
  `test: [CMD, node, -e, "require('http').get('http://127.0.0.1:3000/', r => process.exit(r.statusCode < 500 ? 0 : 1)).on('error', () => process.exit(1))"]`.
- Python, when the image is a Python app (the sample app's check):
  `test: [CMD, python, -c, "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4).status == 200 else 1)"]`.
- A shell with `/dev/tcp` (bash only), when the app has no health page and
  an open port is the best sign of life:
  `test: [CMD, bash, -c, "exec 3<>/dev/tcp/127.0.0.1/3000"]`.

Give `start_period` the time the app takes to start on a busy one-vCPU
server, which is several times longer than on a laptop: 120 seconds is the
least, and a heavy app needs more.

### A small wrapper image, when nothing else works

Some images cannot be made to meet a rule from the outside: an app that must
have a passwd entry for its uid, an entrypoint that cannot be skipped because
it writes configuration from the settings, or an image with no way to run a
health check. Build a small image on top of the published one, in a
repository of your own, and publish it to GHCR with a pinned digest:

```dockerfile
FROM louislam/uptime-kuma:1.23.16@sha256:431fee3be822b04861cf0e35daf4beef6b7cb37391c5f26c3ad6e12ce280fe18
# A passwd entry for the uid the server runs the app as.
USER root
RUN echo 'kuma:x:10050:10050::/app/data:/usr/sbin/nologin' >> /etc/passwd
USER 10050:10050
ENTRYPOINT ["/usr/bin/dumb-init", "--"]
CMD ["node", "server/server.js"]
```

Keep the wrapper to the changes the rules need, so that taking an upstream
release means changing only the `FROM` line. The handover then names the
wrapper's image.

### When the image needs what the rules forbid

The format cannot ask for a published port, an added capability, a
privileged container, the Docker socket or the host's network, and the
compose audit fails any of them. An app that needs one of these does not
belong on a shared server without a recorded exception (docs/08, the
accepted-exceptions register), and the files for such an app are written by
hand following docs/04. An app that needs a database of its own beside it,
such as Postgres, is also written by hand for now: register the app with its
SQLite option where it has one, and otherwise write the database service
beside it by hand, on a private network of the app's own (docs/04).
