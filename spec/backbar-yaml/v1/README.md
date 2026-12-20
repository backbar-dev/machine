# `backbar.yaml`, version 1

This page defines version 1 of `backbar.yaml`, the file that says what an app is and what it asks for, and of `backbar-decisions.yaml`, the file that says what one server allows one copy of that app. The page also says how the proxy and the sign-in service enforce what the two files declare.

This folder holds:

- `README.md`, this definition;
- `backbar.schema.json`, a JSON Schema (draft 2020-12) for `backbar.yaml`;
- `backbar-decisions.schema.json`, a JSON Schema (draft 2020-12) for `backbar-decisions.yaml`;
- `examples/valid/` and `examples/invalid/`, the shared examples that every tool reading these files tests against.

**The schemas and the examples.** A schema checks the rules that one file can show on its own. A rule that compares two keys, two files or a file with the server needs a tool, and a note marked **Tool check** beside the rule says so. An example's file name ends in `.backbar.yaml` or `.backbar-decisions.yaml`, which names its schema. A `backbar.yaml` example and a decisions example with the same name before that ending are a pair for one copy. The folder `examples/valid/two-copies/` holds one `backbar.yaml` and the decisions files of two copies of it. Every example begins with a `# check:` line that says who can judge it. `schema` means that the JSON Schema decides it, so every reader does. `file` means that the file check decides it from `backbar.yaml` alone, so Circuit and Machine both do. `tool` means that only Machine can judge it, because the verdict needs the decisions file or the server, and Circuit skips it. An example that holds a third-party form is `tool` unless `backbar.yaml` alone already refuses it. In an invalid example, a `# breaks:` line follows and names the one rule it breaks. An invalid example marked `file` or `tool` passes its schema. Every `pattern` in the schemas is read as ECMA-262 reads it, which JSON Schema requires: `$` matches only at the end of the string. Python's `re`, and `jsonschema` with it, also lets `$` match before a final newline. An implementation must treat `$` as the end of the string, for example with `\Z` in Python, and the examples whose values end in a newline test this. `scripts/tests/test_backbar_yaml_spec.py` in this repository checks every example against these markings.

`backbar-server.yaml` (A8) is not given a schema here, because A8 lists only the keys this definition uses and not the whole file.

# Part A · The definition

## A1. Two files, two kinds of app

**The two files.**
- `backbar.yaml` says what an app is and what it asks for.
- `backbar-decisions.yaml` says what one server allows one copy of that app.

The server repository holds both in the copy's folder, `apps/<copy>/`. The folder's name is the copy's name. That name is also the app's name at the sign-in service, and the name of its web service. The proxy serves redirect hosts and parked hosts directly (A13.2).

**Two copies of one app.** Each copy has its own folder. Both folders hold the same `backbar.yaml`, unchanged, and each holds its own `backbar-decisions.yaml`. The `name` in `backbar.yaml` is only the folder name that `backbar app add` suggests for a first copy; the platform never reads it to name a running copy.

**Who writes `backbar.yaml`.**
- For an app built for Backbar, the app's author writes it at the root of the app's repository. The app's CI reads `backbar.yaml` and writes its contents as a JSON object in the image label `run.backbar.declaration`. For example, `site: {}` becomes `"site": {}`. Keep omitted defaults absent. Use the same JSON text for every platform in the image. A7 uses the exact bytes of the JSON label for the attestation.
- For an image built elsewhere, the server's administrator writes it, usually with `backbar declare --image <image>`, which reads the image's port, volumes and health check, and leaves out every key whose default serves.

**When the label matters.** At each deploy, the platform compares the image's label with the copy's file.
- If the label is present, Machine refuses the image when the label is invalid JSON or the data differs from the copy's file. Spacing and key order do not affect this comparison.
- An image with no label is accepted, and the report says that its declaration was written by the server's administrator.

**How a change reaches the server.** A change to either file, or to the server's own settings, is accepted only under the two-signature rule in A7.

**The two kinds of app.**
- **An app built for Backbar** declares each route, and the platform enforces each one. It is *connected* by default. It is *verified* when its image carries a build attestation from Circuit's CI, which also checks who may read each record.
- **A third-party product** is an app the owner has granted third-party treatment in the decisions file, as `third_party` under `grants:`. An app never claims this for itself. Without the grant, the coarse forms in A4 are refused.

## A2. `backbar.yaml`

### A2.1 Keys

The keys below are required unless they are marked optional. A key with a default is left out unless the default does not serve. Nobody is asked for a value that the tool writes: the image digests, each webhook's secret and each copy's subdomain (A7, A12). In the Report column, **E** means enforced by the platform, **S** means stated and not checked, and **A** means left to the app.

| Key | Values | Meaning | Enforced by | Report |
|---|---|---|---|---|
| `backbar` | `1` | The schema number. Version 1 accepts only `1`. From version 2 on, a server accepts the current number and the one before. | The file check | |
| `name` | A name (A2.6) | The default copy name, used when a copy's folder is created | The file check | |
| `title` | Text | The name people see | The sign-in pages | |
| `site.port` | Optional; 1024 to 65535, default 8080 | The port the app listens on. Machine supplies the same value as `PORT` (A6). For an image built elsewhere, `backbar declare` writes the port the image exposes when it is not 8080. | Machine | |
| `site.health.command` | Optional; a list, `[CMD, <program>, <arguments>…]` or `[CMD-SHELL, <one command line>]` | The check Docker runs inside the container. An exit status of 0 means healthy. When it is absent, Docker runs no check, and the deploy asks the app for `site.health.path` with `GET`, from the proxy's own container straight to `site.port`, without identity, and waits for any answer below 500 within its time limit (tested by the round 19 break). An app whose `/` is slow, or answers 500 or above while the app is healthy, declares a quick path that answers below 500 when the app is ready, such as `site.health.path: /healthz`, or declares a `site.health.command`. For an image built elsewhere, `backbar declare` writes a command that requests `site.health.path` when the image has a client for it, and otherwise leaves the key out. Circuit's starter writes one. | Docker, and the deploy, which waits for the container to be healthy or for the app's answer | E |
| `site.health.interval`, `site.health.start_period` | Optional; whole seconds (A2.6), default `30s` and `120s` | How often Docker runs `site.health.command`, and how long a new container may take to become healthy before a failed check counts. Live apps check every 15 seconds, and one needs 360 seconds to start (`health_lines` in `scripts/server/render-backbar-compose.py`, tested by `test_the_container_settings_live_apps_use`). <!-- CV-434 --> | Docker | |
| `site.health.path` | Optional; a path, default `/` | The path the deploy requests when `site.health.command` is absent. `site.health` may hold `path` alone, `command` alone, or both, and each is optional. It is also the path `backbar declare` uses when it writes `site.health.command`. | The deploy, and `backbar declare` | |
| `run.entrypoint`, `run.command`, `run.environment` | Optional. The first two are lists of strings; `run.environment` maps setting names to text. | How to start an image built elsewhere. `run.environment` may not set a name the platform supplies, except `TZ`, with which the app keeps its own time zone (A6). <!-- CV-437 --> A value may name one of the copy's declared settings as `${NAME}`, or `${BACKBAR_PROXY_ADDRESS}` (A6), as a service's `environment` may (A5). A fixed value that the administrator never changes belongs here; a value the administrator may change is a setting with a `default`. | Compose, rendered by Machine | |
| `run.init` | Optional; `true` or `false`, default `false` | Docker runs an init process as the container's first process, which reaps the child processes that a program leaves behind, as two live containers need. <!-- CV-435 --> | Compose, rendered by Machine | |
| `data.class` | `none`, `personal`, `health` | The most sensitive information the app holds. For an image whose contents are unknown, the administrator declares the most sensitive information that people will put into this copy, and `personal` when unsure. | Compared with the grant | E |
| `data.retention` | Optional; whole days, such as `365d` (A2.6) | How long the app keeps a person's records | Nothing | S |
| `storage[]` | Optional | Every folder the app writes, as a path inside the container (A2.2) | A read-only root, with volumes at these folders only | E |
| `roles[]` | Optional | Roles beyond `user`, each with `name` and `label`, and optionally `card: true`, which marks an ordinary role that an emergency card may also hold (A3) | The sign-in service's roles | E |
| `site` and `routes[]` | Required. Version 1 has no app without a site. | A3, or A4 for a third-party product | The proxy | E |
| `browser` | Optional object | The browser policy an app built for Backbar asks the proxy to send (A2.5). A third-party product sets its own policy (A4). | The proxy for an app built for Backbar | E for the app, A for the product |
| `browser.hosts[]` | Optional | Outside hosts a page loads from or sends to, each with `use`. A copy on the same server is never named here (A2.5). | The proxy's content security policy | E |
| `browser.inline_scripts`, `browser.inline_styles` | Optional; `true` or `false`, default `false` | Whether pages use inline script or style | The proxy's policy | E |
| `browser.framable` | Optional; `true` or `false`, default `false` | Whether another copy on the server may frame the app. The grant names which copies. A third-party product cannot ask it (A2.5). | The proxy's policy | E |
| `outbound` | Optional; a list of hosts, each with `host` and, optionally, `purpose`; or, for a third-party product only, the text `any` (A4) | Outside hosts the server side calls. The mail relay is not listed here, because `email` opens it. | The egress proxy | E; the purpose text is S; `any` is S |
| `email` | Optional; `{ purpose }`, where `purpose` is required | Whether the app sends mail | The relay settings are supplied only with a grant | E; the purpose text is S |
| `directory[]` | Optional extension; each entry `{ group }` | Groups whose members the app reads when nobody is signed in, from the sign-in service's members endpoint (A10.5) | The sign-in service, after its administrator has started each group's feed | E |
| `settings[]` | Optional | Every setting the app reads, each with `name`, `secret` (`true` or `false`), `required` (`true` or `false`), and optionally `purpose` and `default`. `default` is text, allowed only with `secret: false`, and is the value when the administrator sets none, such as `redis:6379` for the app's own service. The administrator sets each value in the server repository's `secrets/apps/<copy>/.env.sops` with `scripts/set-app-secret.sh`, and the deploy writes it to the copy's `.env` on the server, as it does for every app today. <!-- CV-235 --> | `set-app-secret.sh` and the deploy | E; the purpose text is S |
| `services[]` | Optional | Extra containers (A5) | Machine | E |
| `relax`, `capabilities` | Optional; as for a service (A2.3, A5) | Protections the web service goes without, such as a product image that starts as root. Each needs a grant. | Machine | E |
| `resources.memory` | Optional; a memory size (A2.6), default from the server, 256m | The web service's memory ceiling. The author writes it only above the default, which needs a grant. | Docker | E |
| `resources.pids` | Optional; a process limit (A2.6), default from the server, 128 | The most processes the web service may run. Live apps use from 32 to 512. No grant is needed, because the limit protects the server and not the information. <!-- CV-433 --> | Docker | |
| `login` | Optional, for a third-party product only; `own` | The product has its own sign-in as well (A4) | Nothing | S |
| `websocket`, `max_body` | Optional, at the top level, for a third-party product only | One value for the whole site (A4) | The proxy | E |
| `deploy.migration` | Optional; `none`, `compatible` or `incompatible`, default `incompatible` | Whether the previous release still reads this release's data | The deploy's decision to roll back | S |
| `circuit` | Optional; an object | Records and libraries, for a verified app. Circuit's own published schema defines the contents. The platform reads them only when the image carries Circuit's attestation, and otherwise ignores them. | Circuit | E, when verified |

**`$` in the file.** Every `$` in `backbar.yaml` is literal, apart from an exact `${NAME}` in `run.environment` or a service's `environment` that names one of the copy's declared settings, or `${BACKBAR_PROXY_ADDRESS}`. Machine substitutes each `${NAME}` itself, from the copy's own settings, writes `${BACKBAR_PROXY_ADDRESS}` as the copy's literal proxy IP address and never from `.env`, and writes every other `$` into the compose file as `$$`, so Compose resolves nothing from the deploy's environment. A shell's `$PORT` in a `CMD-SHELL` health command therefore reaches the shell unchanged (tested against Compose). Machine writes every `$` in a substituted value as `$$` too, so a value is never read again: an administrator's `k9$Qx27` arrives intact, and a default of `${CMS_AUTH_GATEWAY_SECRET}` arrives as that literal text (tested against Compose).

### A2.2 Storage

Each entry names a folder inside the container, never a file. A segment of the path may begin with a dot, as a product's `/app/.tmp` does, and is never `.` or `..` alone (the schema's `folder`). <!-- CV-427 --> Machine names each `data` and `cache` volume from its folder, in lower case with every run of other characters written as `_`, so the file check refuses two folders of one container that would share a volume's name, such as `/app/.tmp` and `/app/tmp` (`check_storage` in `scripts/server/backbarlib.py`). The platform never guesses from a name, so `/data/app.db` is a folder called `app.db`. Each `data` and `cache` folder is a volume created empty: the image's own files at that path are not copied into it.

- **`kind`** is one of:
  - `data`, a volume that is backed up;
  - `cache`, a volume that is not backed up;
  - `temp`, memory, which is emptied at each start and may set `size`, a size (A2.6).
- **`backup`** is optional for `data`, and refused for `cache` and `temp`. It names the method that backs the folder up. Version 1 has four methods, and a later version adds others, such as a dump for MariaDB, without breaking any file:
  - `files`, the default when `backup` is absent. Each night, while the app runs, the backup job copies the folder. A file that begins with the SQLite header is copied through SQLite's online backup, which gives a consistent copy of that database while the app writes. A file named `X-wal`, `X-shm` or `X-journal` is left out only when a file `X` lies beside it and begins with the SQLite header, because the copy of `X` already holds what it holds. Every other file is copied as it stands, whatever its name (round 19 break, B1). Each SQLite database is copied at its own moment, so two databases that the app writes in one transaction, one attached to the other, may not agree with each other in the copy (tested by the round 19 break, B2). The default is therefore safe for an app's SQLite databases and for its plain files alike (tested, B1);
  - `sqlite`, the same copy, with one addition: when the folder holds no SQLite database the job can copy, that night's backup fails, and the administrator is told by the server's alert and in the report. `sqlite` is allowed on a folder of any container whose image is not on the list of engines;
  - `postgres`, a dump of the database that the container's `POSTGRES_DB` names, for a container that runs PostgreSQL. `POSTGRES_DB` has at most 34 characters (A5). A PostgreSQL container has at most one such folder, and a copy may have several PostgreSQL containers, each dumped on its own;
  - `none`, no backup, only with the owner's `unbacked` grant (A7).

**Known database engines.** A copy of a database's files taken while it writes may not restore: a copy of MariaDB's files failed to start one time in three (tested by the round 17 break). The file check therefore takes the last path component of each container's image repository, after any registry and before the tag, so `ghcr.io/immich-app/postgres:14` gives `postgres`, and compares it with this fixed list: `postgres`, `postgresql`, `postgis`, `timescaledb`, `pgvector`, `mariadb`, `mysql`, `mysql-server`, `community-server`, `percona`, `percona-server`, `mongo`, `mongodb`, `mongodb-community-server`, `mongodb-enterprise-server`, `redis`, `redis-stack`, `redis-stack-server`, `valkey`, `keydb`, `dragonfly`, `couchdb`, `cassandra`, `neo4j`, `influxdb`, `clickhouse-server`, `elasticsearch`, `opensearch` and `cockroach`. A name that begins with `postgres-`, `postgresql-`, `mariadb-`, `mysql-`, `mongodb-`, `redis-` or `percona-` is on the list too. The comparison refused all 21 engine images that the round 17 and 18 breaks tried and accepted MinIO and nginx (tested by the round 18 break).

A container whose image is on the list:
- may declare no `data` folder at all, as a throwaway test database or a Redis with no volume does. It then keeps nothing between restarts, so nothing can be lost, no question is asked, and the report says: "Container cache keeps nothing between restarts." (E);
- states the `backup` of each `data` folder it declares, which is `postgres` where that applies and otherwise `none` with the owner's grant, because neither `files` nor `sqlite`, written or by default, may apply to it;
- declares no `cache` folder. A Redis used only as a cache therefore either declares no folder, and keeps nothing between restarts, or declares its `/data` as `data` with `backup: none`, which puts the unbacked question to the owner (owner, 16 December 2026).

For an image that is not on the list, the platform cannot tell whether a database other than SQLite lives in a folder that it copies as files, and the report says so (A11).

**Where the backup's settings live.** Machine writes each copy's `backup.plan` from `storage`, and the deploy adds it to the copy's backup settings, `secrets/backup/services/<copy>.env.sops`, which hold the backup's repository and password. The plan takes the place of the settings that a hand-written app writes into that file itself, with the same result (`backup_plan` in `scripts/server/render-backbar-compose.py`; `backup/backup.sh`). <!-- CV-236 --> The platform also backs up the sign-in service's own data, with its settings in `secrets/backup/services/auth.env.sops`, as it does today. <!-- CV-237 -->

**What the file check refuses here (Tool check).** `files` or `sqlite`, written or by default, and a `cache` folder, on a container whose image is on the list of engines; `postgres` on a folder of a container that does not set `POSTGRES_DB`, or a second `postgres` folder on one container; `none` without its grant.

### A2.3 All the enumerations

| Key | Values |
|---|---|
| `data.class` | `none`, `personal`, `health` |
| `storage[].kind` | `data`, `cache`, `temp` |
| `storage[].backup` | `files` (the default), `sqlite`, `postgres`, `none` |
| `relax` and `services[].relax` | A list of `root` and `writable_root` |
| `capabilities` and `services[].capabilities` | A list of `CHOWN`, `DAC_OVERRIDE`, `FOWNER`, `FSETID`, `KILL`, `SETUID` and `SETGID`, compared as a set |
| `routes[].who` | a role name, `user`, `public`, `webhook`, `platform`. A `webhook` route's path is an address |
| `routes[].readers` | `person` and `network`, always including `person`. Machine adds `card` itself (A3) |
| `routes[].methods` | A list of `GET`, `POST`, `PUT`, `PATCH`, `DELETE` and `OPTIONS`; or, for a third-party product only, the list `[any]`, which holds nothing else |
| `outbound` and `login` in their text forms | `any` and `own` respectively, for a third-party product only |
| `browser.hosts[].use` | `script`, `style`, `image`, `font`, `media`, `connect`, `frame`, `form` |
| `deploy.migration` | `none`, `compatible`, `incompatible` |
| The decisions file's `deploy.strategy` | `recreate`, `blue-green` |
| The decisions file's `deploy.tiers` | `data`, for a service only |
| A webhook grant's `check` | `{ header: <name> }`, `app` |

`user`, `public`, `webhook` and `platform` may not be used as role names. `capabilities` is a key of its own beside `relax`, never a value inside it, and it is allowed only when `relax` holds `root`, because a capability does nothing for a container that runs as its own user (tested by the round 15 break).

### A2.4 A complete example

This is the file for the app whose decisions file is shown in A7. Approvals sit in a folder of their own for `admin`, because a role changes only at an address or a folder, and each requester's calendar feed is a public folder. The site listens on 8080, the default, so `site.port` is left out, and `/uploads` takes the default backup (tested: the file check accepts it).

```yaml
backbar: 1
name: requests
title: Equipment requests
site:
  health: { command: [CMD, /app/requests, healthcheck] }
data: { class: personal, retention: 730d }
storage:
  - { path: /data, kind: data, backup: sqlite }
  - { path: /uploads, kind: data }                  # backed up as files, the default
  - { path: /tmp, kind: temp, size: 64m }
roles:
  - { name: admin, label: Approver }
routes:
  - { path: /, methods: [GET], who: public }
  - { path: /requests/**, methods: [GET, POST], who: user }
  - { path: /approvals/**, methods: [GET, POST], who: admin }
  - { path: /attachments/**, methods: [GET, POST], who: user, max_body: 20m }
  - { path: /exports/**, methods: [GET], who: admin, download: true }
  - { path: /calendar/feeds/**, methods: [GET], who: public }
  - { path: /board, methods: [GET], who: user, readers: [person, network] }
  - { path: /live, methods: [GET], who: user, websocket: true }
  - { path: /hooks/mail, methods: [POST], who: webhook }
browser:
  hosts: [{ host: cdn.jsdelivr.net, use: [script] }]
  inline_scripts: true
  framable: true
outbound: [{ host: api.bom.gov.au, purpose: "the forecast on the ward board" }]
email: { purpose: "Tell a requester that the request was answered" }
directory: [{ group: volunteers }]
settings:
  - { name: SECRET_KEY, secret: true, required: true, purpose: "signs the app's own cookies" }
  - { name: REPORT_FOOTER, secret: false, required: false, default: "Printed by the equipment store" }
resources: { memory: 512m }
deploy: { migration: compatible }
```

### A2.5 The browser policy when `browser` is absent

With no `browser` key, the proxy sends this content security policy on every response of an app built for Backbar. An app's stricter restrictions apply alongside the platform policy (A13.4). A page must satisfy both policies. The app cannot supply reporting destinations. A third-party product receives no policy from the proxy, and keeps its own (A4). The app's own policy keeps its nonces and hashes. The proxy copies none of them into the platform policy. An app built for Backbar serves its scripts as files unless `browser.inline_scripts` is granted. This grant relaxes only the platform policy. A script that every framed page loads, such as Circuit's `/kit-frame.js`, is declared as a public `GET` route, because it holds no data and a framed page may be public or shown to a network reader. Only an app built on Circuit loads that script, so any other app, a Rails app for example, declares no such route and needs nothing more to be framed.

`default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; connect-src 'self'; object-src 'none'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'`

- A page's own `fetch()` and WebSocket calls to its own origin are allowed, by `connect-src 'self'`.
- A page's own form posts are allowed, by `form-action 'self'`.
- A page may not load from any other host, fetch from one, run inline script or style, or be framed.
- A page can still send data to another host by navigating, or through WebRTC, which neither Chromium nor WebKit holds to `connect-src` (tested). No header closes WebRTC.

**Service workers.** An app may run a service worker whose script sits in a folder, such as `/static/sw.js`, and the worker's scope is then at most that folder. The proxy refuses with 403 a worker script in the root folder, which browsers fetch with the header `Service-Worker`, and deletes `Service-Worker-Allowed` from every answer, so no worker can take the scope `/`. Once the old registration is gone, a worker cannot control `/_backbar/`, including the sign-out form (tested in Chromium and WebKit). A worker that a browser registered before this rule stays until it is unregistered. The switch must remove existing root registrations (A13.4).
- Each `browser` ask adds only what it names. A host is added to the directive for each of its uses, and a use whose directive is absent above, `media` or `frame`, adds that directive as `'self'` and the host. `inline_scripts` and `inline_styles` add `'unsafe-inline'` to `script-src` and `style-src`. A granted `framable` sets `frame-ancestors` to `'self'` and the granted copies' origins (tested). The proxy deletes the app's own `X-Frame-Options` from every response of an app built for Backbar, so that `frame-ancestors` alone decides (untested in a browser). A third-party product keeps its own. The proxy adds `X-Frame-Options: DENY` to each answer of a third-party product that carries no `X-Frame-Options` of its own, on its public parts as on the rest, and to each error answer that the proxy gives for a product (tested). A product that sends no frame header of its own therefore cannot be framed, and otherwise the product's own headers decide wherever the proxy lets a frame load through (A9). A browser that receives a product's own `frame-ancestors` beside the added `X-Frame-Options` follows `frame-ancestors`, as CSP Level 3 requires (read; untested in a browser).

**Framing between copies.** Only an app built for Backbar may be framed by another copy. A third-party product cannot ask `browser.framable` in version 1, and Machine refuses a product that asks it, so a product is never framed by another copy through a grant (owner, 17 December 2026). When `backbar.yaml` uses a form of A4 and asks `browser.framable`, the file check refuses it from that file alone, because only the `third_party` grant allows the form and no decisions file can then make the copy framable. Otherwise the check of the two files refuses a product that asks `browser.framable` or holds its grant. Nobody writes a copy's host name. The copy that is framed asks `browser.framable`, and its grant names the copies that may frame it. The proxy then adds the framed copy's origin to `frame-src` in each named copy's policy (untested), so the framing copy declares nothing. Inside a frame, a person sees the framed copy's pages only when already signed in there, because the sign-in host cannot be framed (A10.3). A person who is not signed in there, or who holds no role in the framed copy, never sees its pages. With Interlock, the frame shows the browser's blocked-frame page, because Interlock's refusal from `/verify` also refuses framing.

### A2.6 Names, hosts, sizes and durations

These forms are Machine's existing checks.

| Form | Rule | Used by |
|---|---|---|
| A name | `^[a-z][a-z0-9-]{0,62}$`, with no `--` or trailing `-`. Machine reserves `auth`, `caddy`, `ci-smoke`, `egress`, names beginning `auth-`, `caddy-`, `deploy-` or `egress-`, and names ending in `-init` (including `-uid-init`). Machine names a copy's services `<copy>--<service>`, so two copies' service names never meet. | `name`, and the copy's folder |
| A role | `^[a-z][a-z0-9_-]{0,31}$`, and not `user`, `public`, `webhook` or `platform` | `roles[].name` |
| A service | `^[a-z][a-z0-9-]{0,31}$`, excluding `app`, `files`, `uid-init`, names ending in `-uid-init` and names containing `--` | `services[].name`, the name by which the app reaches the service on the copy's private network. The container itself is named `<copy>--<service>`. `web` is not reserved, although the report names the web service `web` (A11). |
| A setting | `^[A-Z][A-Z0-9_]{0,127}$`, and not a name the platform supplies (A6) | `settings[].name`, environment keys |
| A network or group | `^[a-z0-9][a-z0-9_-]{0,63}$`. The sign-in service's administrator names each network and its IP addresses in the sign-in service. `backbar.yaml` never names a network; the owner names one in the decisions file. A group in `directory[]` is never `admin`, `user` or `guest`, because the sign-in service never gives an app the members of those roles (Machine's route renderer refuses them, `docker/render-caddy-routes.sh`). <!-- CV-294 --> | network grants, `directory[].group` |
| A DNS label | `^[a-z0-9]([a-z0-9-]*[a-z0-9])?$`, at most 63 characters | A copy's `subdomain` except at the apex (A7) |
| A host | A lower-case DNS name with at least one dot, with no wildcard and no port. Mail goes through `email` alone, so an `outbound` host names no mail port. | `outbound[].host`, `browser.hosts[].host` |
| A header name | `^[A-Za-z][A-Za-z0-9-]{0,63}$`, and not one beginning `Remote-`, `X-Auth-` or `X-Forwarded-`, nor `Cookie`, `Authorization`, `Host`, `Connection`, `Upgrade`, `Origin`, `Trailer` or one beginning `Sec-`, nor any name or family that A9 strips | a webhook grant's `check.header` |
| A text | One line of 1 to 200 characters, with no control character (U+0000 to U+001F and U+007F to U+009F, which include the tab and line breaks), no U+2028 or U+2029, no lone surrogate, and no bidirectional control (U+202A to U+202E, U+2066 to U+2069). A label or `card_page` has at most 64 characters. Machine refuses the file before it renders anything, so no text can add a line or a field to the roles manifest (A10.5). | `title`, `roles[].label`, `card_page`, every `purpose` and every `why` |
| A body size | `^[1-9][0-9]{0,5}[kmg]$`, decimal | `max_body` |
| A memory size | `^[1-9][0-9]{0,5}[kmg]$`, binary, and at least `16m` for a ceiling | `resources.memory`, `services[].memory`, `temp` `size` |
| Whole days | `^[1-9][0-9]{0,4}d$` | `data.retention` |
| Whole seconds | `^[1-9][0-9]{0,3}s$` | a health check's `interval` and `start_period` |
| A process limit | A whole number from 16 to 1024 | `resources.pids`, `services[].pids` |

A body size is decimal: `k` is 1,000 bytes, `m` is 1,000,000 and `g` is 1,000,000,000, as Caddy counts `KB`, `MB` and `GB`, and Machine writes `1m` as `1MB` (tested). "50 MB" is therefore written `50m`. A memory size is binary: `k` is 1,024 bytes, `m` is 1,048,576 and `g` is 1,073,741,824, as Docker reads them, so `256m` is 256 MiB, and Machine passes the value to Docker unchanged (tested: `-m 16m` gives a ceiling of 16,777,216 bytes, and a `tmpfs` of `size=1m` holds 1,048,576).

## A3. Routes

**Patterns.** Each route has a pattern of one of two shapes.
- An **address** is a path of literal segments, such as `/admin/report` or `/robots.txt`, or `/` itself.
- A **folder** is literal segments followed by `/**`, such as `/admin/**`. `/**` is the whole site.
- A literal segment uses ASCII letters, digits and `- . _ ~`. A folder uses lower-case letters. An address may contain capitals and then answers only to its exact spelling (A13.2). `**` appears only as the final segment of a folder, and no segment may hold a `*` of any other kind, so `/requests/*/approve`, `/calendar/*.ics` and `page*` are refused. A pattern has at most 16 segments.
- Nothing at `/_backbar` or under `/_backbar/` may be declared. On every copy's host, the proxy sends that prefix to the sign-in service before it tries any declared route, so `/**` never covers it. The proxy recognises the prefix in any ASCII case, so `/_BACKBAR/x` reaches the sign-in service too. On an app built for Backbar, a path with `%` is refused with 400 before this step. On a third-party product, whose path rule is wider, the proxy also recognises the prefix after decoding, so `/%5Fbackbar/x` reaches the sign-in service.

**The stem.** The stem of a name is the text before its first dot, after any leading dots: the stem of `report.json` is `report`, and `.well-known` is its own stem. Rails, Express and several other frameworks send a name and the same name with any format suffix to one action, so the rules below treat a name and its suffixed forms as one.

**Overlap.** Two patterns overlap when one request path could be named by both. Two addresses overlap when their segments are equal and their final segments have the same stem. A folder overlaps every address and folder beneath it, its own address and that address's suffixed forms included. `/admin/**` therefore overlaps `/admin`, `/admin.json`, `/admin/team` and `/admin/team/**`.

**Openings.** A route is an **opening** when it admits someone that the route around it, or a route on the same pattern, does not admit. A public `/admin/help` inside `/admin/**` for `admin` is an opening, and so are a `user` address `/admin/team` and a `user` folder `/admin/team/**` inside it, and a public `/static/**` inside a `user` `/**`. A route is never an opening merely for being stricter than the route around it, so `/report` for `admin` inside a `user` `/**` is not one. This is the only definition of an opening in this document.

**Webhooks.** A webhook is a public route with a check. Its pattern is an address, never a folder. In the four rules it counts as public, except in rule 3, where it admits only its own senders. A webhook sits only inside a public folder or outside every folder, such as `/hooks/mail` beside `/app/**`. The file check refuses a webhook inside a folder for any role, `user` included, whatever methods the folder allows. A webhook's address carries no other route. Otherwise a webhook that allows `GET` beside a `POST` route for a role could be reached with `_method=GET` without the webhook's secret. Some providers verify a webhook with `GET`, so a webhook may still allow it (owner, 16 December 2026). Rails, Express and other frameworks let a `POST` body name another method with `_method`, so a `POST` to the webhook, which anyone with the secret can send, or anyone at all with `check: app`, could run whatever action the framework keeps for that path under the folder's role. The folder's declared methods do not prevent this, because they do not limit the actions the framework has (tested by the round 19 break: a stranger's `POST /admin/hooks/import` with `_method=GET` ran `admin#item` on Rails and Express inside an `admin` folder that allowed only `POST`).

An app whose whole site is one `user` folder, `/**`, declares its webhooks beside the site's folders instead, by naming the site's own top-level folders in place of `/**`:

```yaml
routes:
  - { path: /, methods: [GET], who: user }
  - { path: /requests/**, methods: [GET, POST], who: user }
  - { path: /assets/**, methods: [GET], who: user }
  - { path: /hooks/mail, methods: [POST], who: webhook }
```

A path under no declared folder, such as `/other`, still meets a gate that asks for a person (A9), so leaving `/**` out opens nothing.

**The four rules.** Machine's file check applies four rules, each a comparison of patterns. The check tries no requests and has no limit on the work it does, so it gives the same answer for every file of the same size.
1. **A role changes only at a folder or an address.** Two routes on overlapping patterns must have the same `who`, `readers` and `check`, unless one lies inside the other as written and either admits no more than the route around it, or admits everyone the route around it admits, which makes it an opening. An address may also differ from an overlapping route if the address admits no more than that route. Two rules neither of which admits everyone the other admits are refused when one lies inside the other, such as an `admin` folder inside a `staff` folder, because no spelling could then be given safely to either (tested: the enumeration found this shape answered by the wrong route until the rule refused it). Rule 1 also applies to two routes on the same address or folder: one must admit everyone the other admits. Otherwise each would count as an opening against the other, and loose spellings would fall to a looser route around them (owner, 16 December 2026).
2. **Names that differ only in a suffix share one rule.** Addresses and folders in the same folder whose names have the same stem have the same `who`, `readers` and `check`, so `/report` and `/report.json` go together, and so do `/admin/**` and `/admin.json`. Each webhook's header check is its own, because each grant has its own secret, so `/hooks` and `/hooks.json` with header checks are refused, and the same pair with `check: app` is accepted (tested).
3. **A `POST` is no more open than any route around it.** A route that allows `POST` admits no more than every other route on the same pattern or on a folder that contains its pattern, whatever methods that route allows. A framework may keep actions for methods the file does not declare, and a `POST` body can name any of them with `_method`. In this comparison a webhook admits only its own senders, not everyone.
4. **An opening contains no route.** An opening answers only to its exact spelling, so a route declared inside an opening folder would see its own loose spellings answered by the opening. No route may therefore lie inside an opening folder. One route is exempt: the opening folder's own address, such as `/admin/team` beside `/admin/team/**`, when it has the same `who`, readers, check and methods, because rule 2 already makes the two one rule. The same address with other readers or other methods is refused. A `user` folder `/admin/team/**` inside `/admin/**` for `admin` is accepted, and nothing but its own address may be declared inside it. A `user` folder `/members/**` inside a public `/**` is accepted, because `/members/**` is stricter than the site and the site is not an opening. Revision 16's rule, "no opening inside a looser opening", is replaced: the new rule closes the round 17 break's leak in the same way, and it is simpler to state and to check (tested: all fifteen reference apps pass, and no file that revision 16 accepted in any corpus is refused for it, B1).

As before, no method may be allowed by two routes on one pattern, `GET` includes `HEAD`, and `[any]` includes every method.

**Addresses with capitals.** The proxy matches the whole address as written, with no added slash. An address with capitals reserves its whole class, including other cases, suffixes and the final slash. The proxy answers every other spelling in that class with 404 before trying any folder. A second address whose class overlaps that class is refused at declaration time. Several methods may share the same address under the four rules. The reserved prefix `/_backbar` still applies in every case.

**Which route answers a request.** The proxy first finds the request's pattern, then the route.
- The request's pattern is the address the request names, if a route declares that address; otherwise the deepest folder the request falls under. A request with no pattern reaches no app.
- **A public route, a webhook and every opening answer only to their exact spelling.** A lower-case address accepts one final slash unless it is an opening. The slash form is not the opening's, and goes to whichever route answers it otherwise: the enclosing folder, or the route on the same pattern, which answers 405 for a method it does not allow. So `/admin/help/` goes to `/admin/**` when `/admin/help` is public (owner, 16 December 2026). The exact form of an opening at `/` is `/` alone. Otherwise Django and Go's ServeMux, which send `/admin/help/` to the folder's action, would run that action for a public request. A folder, other than `/**`, names only the paths of letters, digits and `- . _ ~` beneath it, never its own address. Matched by its exact spelling, `/**` names every path, which is its class. So the public `/admin/pub/**` leaves `/admin/pub` to the route around it, and the `user` address `/admin/team` leaves `/admin/Team.json/` to `/admin/**`.
- **Every other route, apart from an address with capitals, answers to its class.** An address names itself in any ASCII case, its stem with any format suffix, and either with one final slash, so `/report` for `admin` answers `/REPORT`, `/report.json` and `/report/`. A folder names its own address in the same way, and everything beneath it in any case, so `/admin/**` answers `/Admin`, `/admin.json` and `/admin/x`. Only ASCII letters fold.
- **Every other spelling of a webhook's address is refused with 404**, to anyone, before any folder is tried: the address in any other ASCII case, or with any format suffix. A spelling that the webhook does not answer would otherwise fall to the route around it, which could pass a request without the secret to the webhook's action (tested: on Rails, Express and Django, without this refusal a stranger reached the webhook's action at `/hooks/mail.json` and `/HOOKS/MAIL` inside a public site; with it, nobody did, B1).
- Within the request's pattern, a request goes to the route that allows its method. A wrong method is answered 405, to anyone, and never falls through to another pattern.

**What the proxy guarantees, and what the author vouches for.** The proxy refuses alternate spellings of addresses with capitals and webhooks as specified above. For other openings an alternate spelling meets the stricter route around it, which rule 4 keeps from being another opening, or the route on the same pattern, which answers 405 for a method it does not allow. In the latter cases the request therefore meets the stricter role or stops at the proxy, whichever action the framework would run (tested on Rails, Express and Django, B1). For an opening address, the author vouches that the app answers the address exactly as written, for a method the opening allows, from the opening's own action. For an opening folder, the author vouches that every action the app keeps beneath the folder belongs to the folder, and rule 4 keeps any other route from being declared there. The author vouches for nothing against a route declared inside an opening or beside it. If the app's framework sends that exact path to a stricter action, for example because `get 'admin/:page'` is declared before `get 'admin/help'`, the proxy cannot see it. This duty is the only place where the framework's own order matters.

**Aliases the app adds.** A route covers only the paths it names. If the app's framework adds optional segments, such as a locale scope in Rails or `/:lang?/…` in Express, the author declares each prefixed form as well, for example `/fr/summary` beside `/summary`, or a folder `/fr/**` with the same rule as the site. The proxy cannot see a framework's optional segments.

**What a request path may contain.**
- The path of a request to an app built for Backbar may contain only letters, digits and `- . _ ~`, in segments separated by single slashes. A path that also contains a `%`, a space, brackets, `@`, `;` or a `.` or `..` segment is refused with 400.
- The query string is not examined, so an email address or a file name belongs in the query or the body, and an identifier belongs in the path.
- An action on one item for a stricter role sits in a folder of its own, such as `/manage/swaps/123/approve`, or the app checks the role itself (rule 1 with A2.4).
- Capital letters are allowed, and the proxy forwards the path exactly as it was sent.
- A query string with a key that a parser decodes or normalises to `_method` is refused with 400. That covers any case, a percent-encoded letter such as `%5Fmethod`, the PHP spellings `.method`, `[method`, `+_method` and `_method%00`, and the bracketed forms `[_method]` and `%5B_method%5D` that Express's query parser unwraps (tested). A key such as `payment_method` is not affected. This refusal is a second line of defence behind rule 3, which covers a method named in the body too.
- A request target in absolute form that names another host is refused with 421. The target `*` is answered by the proxy itself: `OPTIONS *` receives 200 with no body, and any other method receives 400. Neither reaches the app (tested).
- A third-party product has the wider path rule in A4.

**`who`.**
- **A role name.** The person must hold that role.
- **`user`.** The person must hold any role in the app.
- **`public`.** Anyone may reach the route, by the owner's grant.
- **`webhook`.** Another server may reach the address, by the owner's grant, which names how the sender is checked. A webhook is a public route with a check.
- **`platform`.** This is reserved. The proxy refuses every request to such a route with 403.

**`readers`.** This is optional, and the default is `[person]`. A list that is written must include `person`.
- `network` admits a reader on a network the sign-in service lists, such as a ward's wall display. A network reader holds no role, and arrives with `Remote-User`, `Remote-Email` and `Remote-Roles` empty. A route that admits network readers must have `who: user`, and it admits a person who holds any role, or a network reader from a network that the owner has granted for this copy. The grant is for the copy, so every route of the copy that admits network readers admits the same networks. No other guarded route admits a network reader. Interlock does not enforce the grant today, and a route admits a network reader by role alone (A10.5). <!-- CV-063 CV-072 CV-075 CV-176 -->
- `card` admits an emergency (break-glass) card. The author never writes it. `card: true` marks an ordinary role that the sign-in service's administrator gives to people, and an emergency card may also hold it. Such a role is called a card role. A route for a card role admits only the role's holders, a card included. A card holds one card role in one app, and never holds `user`. <!-- CV-057 CV-086 CV-113 CV-114 CV-147 CV-264 --> A card can be made only for an app that declares at least one card role and at least one card page, an address whose methods are exactly `[GET]` and which carries `card_page`, a label; a scan of the card lands there. An app that declares card pages but no card role is valid, and no card can be made for it. In an app that declares card pages, Machine adds `card` to the readers of every route whose `who` is a card role or `user`, so a card reaches every page, form and asset that its role reaches, and no other (owner, 16 December 2026). No other guarded route admits a card. A card arrives with `Remote-User` set to `card:` and the card's number, `Remote-Email` empty, and `Remote-Roles` set to the card's role. The card's own label stays at the sign-in service and is not sent. <!-- CV-028 CV-035 --> Interlock today sends a card with `breakglass:` and its label in both `Remote-User` and `Remote-Email` (`internal/server/signed_identity.go`). The values above replace those headers and change nothing else. The pinned service also allows a card to hold `user` (`opensNothing` in `internal/server/breakglass.go`). Replace any such card before switching (A13.1). <!-- CV-057 --> The same matching rules apply to a card page as to any other address (A3). A scan of the card lands at its declared path.
- Both are optional extensions, as is the directory. On a server whose sign-in service lacks one, the app still runs, and a route that needed the extension admits people only: a network reader or a card holder is shown the sign-in page. An app that asks for the directory runs without `GATEWAY_MEMBERS_URL`. The report says plainly that the app is running without a feature it depends on.

**A route's keys.**

| Key | Values | Required | Meaning |
|---|---|---|---|
| `path` | An address or a folder; an address for a webhook | Required | The paths the route covers |
| `methods` | From A2.3 | Required | The methods it allows. `GET` includes `HEAD`. A third-party product may write `[any]`, a list that holds nothing else (A4). |
| `who` | A role name, `user`, `public`, `webhook` or `platform` | Required | Who may reach it |
| `readers` | `person`, `network`; default `[person]` | Optional | Which kinds of reader it admits. Machine adds `card` where A3 says |
| `card_page` | A label | Optional | Only on an address whose methods are exactly `[GET]` and whose `who` is a card role or `user`: the page's name on the card, where a scan lands |
| `max_body` | A body size (A2.6); default `1m`, or `256k` for a webhook | Optional | The largest request body. Above `10m` needs a grant. A body whose declared length is larger is refused with 413 before the route's gate. |
| `download` | `true` or `false`; default `false` | Optional | Sends each response as an attachment |
| `websocket` | `true` or `false`; default `false` | Optional | Allows a WebSocket upgrade on the route, from the app's own origin only. No other upgrade is allowed anywhere, and a request with more than one `Upgrade` line is refused. The proxy deletes `Set-Cookie` from the app's 101 answer. |

**The health check.** Docker runs the container's health check inside the container, against `127.0.0.1` on `site.port`. It reaches the app directly, never through the proxy or the sign-in service, so the path it requests need not be a declared route. The deploy waits until Docker reports the container healthy. When the app declares no command, the deploy instead requests `site.health.path` from the proxy's container straight to the app, as A2.1 says, and that request does not pass the gate. From outside, the health path is treated like any other path. If a route declares it, that route's rule applies. If no route does, a holder of `user` receives 404, and anyone else is sent to sign in.

After the deploy, the platform checks routing and access by requesting `/` through the proxy for each site in the [deploy checks](../../../docs/05-access-model.md#acceptance-probes). If the site's access table lists only gates, the check requires a 302 redirect to a URL with the path `/login`. If the table includes a `public` or `network` row, any status below 500 passes, including 404. A 5xx response or no response fails the check.

**Webhooks.** The grant for a webhook route names how the sender is checked. A webhook address carries one check, so every grant for one webhook address names the same check.
- With `check: { header: <name> }`, `backbar grant` makes a random secret for that grant, so no person writes it, stores it encrypted with the copy's other secrets, and prints it once for the administrator to give the sender. The proxy refuses with 403 a delivery that lacks it or carries the header twice, and deletes the header before the app. The app never receives the secret and needs no code for the check (tested).
- With `check: app`, the proxy passes every delivery to the route, and the app must check the sender itself, for example by the signature the sender's service documents. The app's own key for that check is an ordinary setting with `secret: true`. The report says that the sender is not checked by the platform.
- A webhook route is exempt from the cross-site refusal, because a sender is a server. The exemption covers only that route's own methods and the spellings it answers, never another route on the same pattern (tested).

**What the app receives.**
- `Remote-User` is the key the app stores with a record. For a person it is an opaque key without a colon, which the sign-in service issues when it creates the account and never gives to another account, so an email address reissued to someone else arrives with a new key (A10.2). The app does not parse the key or show it, and shows `Remote-Email` instead. A value that contains a colon is never a person, and a network reader arrives with an empty value.
- `Remote-Email` is the email address the app shows and sends mail to.
- `Remote-Roles` lists every role the person holds in this app.
- `Remote-Reader` is one of `person`, `network` or `card`, and arrives on every admitted request. The proxy copies it to the app with the other identity headers (`GATE_COPIES` in `scripts/server/backbarproxy.py`), so an app can tell a card or a network reader from a person. <!-- CV-031 -->
- **Identity comes only from the proxy's fixed IP address.** An app built for Backbar accepts `Remote-User`, `Remote-Email`, `Remote-Roles` and `Remote-Reader` only on a connection whose source IP address is `BACKBAR_PROXY_ADDRESS` (A6), and treats any other request as a stranger's. The app compares the connection's own IP address, never a forwarded header. The comparison is made on the IP address, and an IPv4-mapped IPv6 address, such as `::ffff:10.232.1.2`, is compared as its IPv4 address, because Node and a Python server listening on `::` report the proxy that way while Go reports the plain IPv4 address (tested by the round 16 break). A signed `Remote-Assertion`, which the sign-in contract lists as optional, may be checked as well, and is never required. <!-- CV-026 --> Interlock signs it with Ed25519, using the seed in its own secret `AUTH_SIGNING_KEY`, and publishes the public keys in `apps/<sign-in service>/signing-keys.pub`, which it reads as `AUTH_SIGNING_KEYS_FILE`; it also sends `Remote-Assertion-ML-DSA-87`, the same claims signed with ML-DSA-87 (Interlock's `internal/config/config.go`; Machine's `GATE_COPIES` copies both). <!-- CV-136 CV-137 --> A hand-written app's snippet asks for the key set with the marker `# scaffold-signed-identity -- <why>`, and the route renderer then mounts the key set read-only at `/etc/vps-auth/signing-keys.pub` in the app's web service (`docker/render-caddy-routes.sh`, docs/07-auth.md, "Signed identity"). `backbar.yaml` has no key for the key set in version 1, so a copy checks identity by the proxy's address alone. <!-- CV-297 -->
- The proxy deletes a client's copy of each of these headers, and of every other header whose name begins `Remote-`, on every route, and a client cannot have them removed after the gate. The deleted names include `Remote-Groups` and `Remote-Name`, which older apps read, and `Remote-Team` and `Remote-Tenant`, which Backbar no longer uses and still strips as a defence (`STRIP_ALWAYS` in `scripts/server/backbarproxy.py`; the catalogue's `strip_client_identity` in Interlock's `deploy/auth.caddy`). <!-- CV-029 CV-030 CV-033 CV-034 retired-term-ok -->
- An app built for Backbar reads no forwarding header except the `X-Forwarded-For`, `X-Forwarded-Proto` and `X-Forwarded-Host` that the proxy writes. The proxy refuses a `Host` with any port but 443, so `Host` and `X-Forwarded-Host` name only the copy's own host name (tested). The proxy's strip list cannot name every header a framework might trust, so Circuit's server ignores the rest.
- The app reads identity from request headers only. The proxy cannot remove the trailers a client sends after an HTTP/1.1 chunked body, because Caddy's server separates them from the headers before any handler runs (tested), so an app must never read identity from a trailer.

## A4. A third-party product

The server owner grants third-party treatment in `backbar-decisions.yaml` with `grants.third_party`. The grant lets a product use the forms below in `backbar.yaml`. The report also tells the owner who sets the product's browser policy.

| Form | Meaning | Report line |
|---|---|---|
| One route `{ path: /**, methods: [any], who: user }`, or a role name in place of `user` | One sign-in rule for the whole site. The product decides its own access within the site. | "Everyone with the role may reach the whole site; the product decides access within it." (E for the sign-in; A within) |
| Further routes with `who: public`, such as `/status/**` | Public parts, by grant | "These parts are public: …" (E) |
| `{ path: /**, methods: [any], who: public }` | A wholly public product, by grant | "The whole site is public." (E) |
| `login: own` | The product has its own sign-in as well. The `third_party` grant covers it. | "Has its own sign-in." (S) |
| `grants.third_party` in the decisions file | The product sets its own browser policy and cross-origin rules. The proxy still applies the `X-Frame-Options` default of A2.5. Machine refuses a `browser.framable` grant for a product. The product's own policy decides whether another site may frame its public pages. | "Sets its own browser policy; not checked." (A) for every third-party product |
| `outbound: any` | Unrestricted network access, granted as `outbound: { any: true, why }` | "Unrestricted network access, not seen by the platform." (S) |
| `outbound` hosts | As for any app | "Container web reaches only: …" (E) |
| `websocket: true` and `max_body` at the top level | One value for the whole site. A WebSocket upgrade is allowed on every part that is not public, and never on a public part. | E |

**`[any]` is a form of version 1.** `methods: [any]` is accepted in `backbar.yaml` by the schema and by the file check, which reads `backbar.yaml` alone. Machine refuses it at the deploy unless the copy holds `grants.third_party`, because only the decisions file can say so. Circuit's own apps never use it, and `circuit routes` never writes it.

**No split by method.** A product's whole-site rule is one route on `/**` with `[any]`. It cannot be split by method, because a product's own sign-in form and pages post across the site, and its WebSocket carries changes that no method names. A rule such as "only editors change pages" is the product's own setting, and the report marks it A.

**Routes.** A third-party product's routes follow A3's four rules, so a public part inside the whole-site rule is an address or a folder, such as `/status/**`, and answers only to its exact spelling.

**What still applies to a third-party product.** Everything the platform can apply from outside the container: the storage, memory and port rules, the service-worker rule of A2.5, the cookie rename, the cross-site refusal, the refusal of another site's embedded requests and frames in browsers that send fetch metadata, the strip of identity and override headers, the upgrade rule, and the sign-in in front of every part that is not public.

**The path rule for a third-party product is wider.** A path may also contain `! $ & ' ( ) * + , = : @`, and a `%` escape whose decoded byte is printable, a space included, and is not one of `% . / ; ? # \`, or is well-formed UTF-8. A dot segment is still refused. Two kinds of escape are refused as well, because a product that routes on the decoded path would read them as plain letters: an escape of an unreserved character (`%2D`, `%30` to `%39`, `%41` to `%5A`, `%5F`, `%61` to `%7A` and `%7E`), and the escaped code points whose case mapping or folding is an ASCII letter (U+0130, U+0131, U+017F, U+212A and U+FB00 to U+FB06). RFC 3986 tells clients to send unreserved characters plain, so no conforming client is refused (tested). A product that normalises paths with NFKC would need the full-width letters refused too, which is untested. The product's own file names, email addresses and encoded titles therefore reach it, and a public part still cannot be escaped with `..;`, `%2e%2e`, full-width dots or a Unicode look-alike of its name (tested).

**How the product trusts the sign-in.** A product that can read a trusted header, such as Grafana, is configured in `run.environment` to read `Remote-User` and `Remote-Email`, and to trust them only from `${BACKBAR_PROXY_ADDRESS}`, in the product's own trusted-source setting, such as `GF_AUTH_PROXY_WHITELIST: "${BACKBAR_PROXY_ADDRESS}"` for Grafana. A setting counts only when the product checks the source of the trusted headers against it, and a setting that governs only whose `X-Forwarded-For` the product believes restricts nothing. The administrator configures the product to read only `Remote-User` and `Remote-Email`. The proxy strips the common trusted-header names, such as `X-WEBAUTH-USER`, from every request, but the list cannot be complete, so a product left on another name relies on its own setting, and the report marks that line A. A product that cannot read one keeps its own login behind the gate, and declares `login: own`.

Tested with Grafana 12.2.0: with no trusted source set, a service on the copy's private network sent `Remote-User: alice` and was signed in as alice; with the source set to the proxy's fixed IP address, the same request received 401, and the proxy's own request was still signed in.

**A product that cannot restrict the source.** When a product reads a trusted header and has a service, the report says at the top of the app's section: "Every container of this copy can sign in to the product as any person." (A), unless the product's environment sets a setting that the platform knows restricts the source of the trusted headers, a setting whose value is exactly `${BACKBAR_PROXY_ADDRESS}`. Version 1 knows one such setting, Grafana's `GF_AUTH_PROXY_WHITELIST`. The report says that a product accepts the sign-in only from the proxy under the same condition only. The `third_party` grant covers the warning, so nothing more is refused.

**A product's own container.** A product's main container counts as a container with its own image, as a service does. Its folders follow A2.2: the default backup copies its files and any SQLite database in them, `backup: sqlite` asserts a SQLite database, and an image on the list of database engines states `none` with the owner's `unbacked` grant, because `postgres` applies only to a service (A5). Uptime Kuma keeps its data in SQLite at `/app/data` and declares `backup: sqlite`, so a night on which the job finds no database to copy is reported as a failure (Kuma's restore path was tested by Machine #31's builder, `evidence/2026-12-16-codex-r16/`; read).

**A product's webhook.** A product's whole-site rule allows every method, so rule 3 refuses a webhook inside it. A product that receives deliveries leaves them to its own sign-in, inside the whole-site rule, or the author adapts it as below.

**Adapting a product.** A product whose source the organisation can change is adapted by replacing the whole-site rule with its real routes, as an app built for Backbar declares them, and by reading `Remote-User` and `Remote-Email` only from `BACKBAR_PROXY_ADDRESS` (A3). The copy then needs no `third_party` grant, and the report states each route. Nothing else in the copy's files changes.

**A product image that starts as root.** The web service may declare `relax` and `capabilities` at the top level of `backbar.yaml`, as a service does (A5), under the same grants and the same seven capabilities. Many product images start as root to set up their folders and then step down to their own user, as MariaDB's own entrypoint did with only the seven capabilities (tested).

## A5. A second container

```yaml
services:
  - name: db
    image: postgres:16-alpine
    storage:
      - { path: /var/lib/postgresql/data, kind: data, backup: postgres }
      - { path: /var/run/postgresql, kind: temp }
      - { path: /tmp, kind: temp }
    memory: 256m
    environment: { POSTGRES_DB: requests, POSTGRES_PASSWORD: "${DATABASE_PASSWORD}" }
  - name: nightly
    image: app                            # the app's own pinned image
    command: [/app/nightly-mail]
    health: { command: [CMD, /app/nightly-mail, --check] }
```

**Which images.** An app built for Backbar keeps its data in SQLite, which is the golden path. A second container may run any image, and the platform does not refuse one for what it runs. It applies every protection it can, and the report names, for each container, each protection it does not apply. A third-party product that needs PostgreSQL brings it as a service, as above. A product that needs another database, such as MongoDB, brings it as a service too, with its data folder declared `backup: none` by grant (A2.2). A service's folders follow A2.2 exactly as the web service's do.

**What a service gets.**
- **Its name, and how the app reaches it.** A service name has no `--` and is not `app` or `files` (A2.6). Machine names the container `<copy>--<service>`, so two copies' services never meet, and the app reaches it on the copy's private network by its plain `name`, such as `db:5432`.
- It joins the copy's private network, which the web service and every service of the copy share, and nothing else. It is never on the copy's proxy network.
- It has no route from the proxy, no published port and no outbound access unless the app's `outbound` grants it.
- By default it runs as its own user, with a read-only root, no Linux capabilities and `no-new-privileges`, under its memory ceiling and the process limit, like the app. The platform creates each of its volumes owned by that user.
- **The copy's own user.** Every container of a copy that runs as the shared user runs instead as a uid of the copy's own, from 60578 upwards, which no other copy and no login account holds. A one-off `<copy>-uid-init` container, with only `CHOWN` and `DAC_OVERRIDE`, gives that uid each file in the copy's volumes that it does not already own, and finds nothing to change after its first run. Machine writes the `scaffold-app-uid` marker into the copy's compose file, and the route renderer records each copy's uid in `.generated/caddy/app-uids.tsv`, which keeps a uid with its copy for good, each copy's services in `app-services.tsv`, and the compose overlay in `app-users.yml` (`docker/render-app-uids.py`). <!-- CV-241 CV-242 CV-243 --> The uid-init container carries the label `vps-scaffold.audit=init-volume-owner`, by which the audit recognises it and accepts its two capabilities. <!-- CV-261 --> Stock MongoDB 8.0 ran this way with one `temp` folder for `/tmp`, served queries, and held no capabilities (tested).

**What no grant can give.** A service, and the web service, never has a bind mount of a host path, the host's network, process or IPC namespace, `group_add`, `sysctls`, `volumes_from`, privileged mode, devices, an unconfined seccomp profile, or `no-new-privileges` turned off. Machine writes none of these, and its gate refuses a compose file that holds any of them, granted or not (the review of Machine #32, H1 and H2).

**Protections a container may go without.** An image that cannot run under one of these protections declares it in `relax`, at the top level for the web service or under `services[]` for a service, and the decisions file grants it with a reason. The grant follows A7's rule, so the administrator's key approves it once.

| `relax` | What the platform then does not apply | Report line |
|---|---|---|
| `root` | The container runs as root | "Container db runs as root inside its own container. Only Docker's isolation separates it from the server." |
| `writable_root` | The container may write outside its declared folders | "Container db can write anywhere in its own file system, which the platform does not back up." |

**Capabilities.** A container that declares `relax: [root]` may also keep capabilities, in the key `capabilities`, from these seven only. The file check refuses every other name, including `DAC_READ_SEARCH`, `NET_RAW`, `NET_ADMIN`, `NET_BIND_SERVICE`, `AUDIT_WRITE`, `SETPCAP`, `MKNOD`, `SETFCAP` and every `SYS_*`, and refuses `capabilities` without `root`.

| Capability | Report line, each ending ", and nothing outside its container" |
|---|---|
| `CHOWN` | "Container db can change the owner of files in its own folders" |
| `DAC_OVERRIDE` | "Container db can read and change any file in its own folders, whoever owns the file" |
| `FOWNER` | "Container db can change the permissions of any file in its own folders" |
| `FSETID` | "Container db can keep special permission marks on files it changes in its own folders; under no-new-privileges the marks grant nothing" |
| `KILL` | "Container db can stop any of its own processes" |
| `SETUID` | "Container db can run its own processes as another user inside its container" |
| `SETGID` | "Container db can run its own processes in another group inside its container" |

The evidence (tested):
- With `root` and `DAC_READ_SEARCH`, a container read another copy's volume through `open_by_handle_at`; with `root` and the seven, with or without `writable_root`, it was refused that read, a mount, a device, the clock, a raw socket and the reboot call.
- `NET_BIND_SERVICE` gives nothing, because a container listened on port 80 without it. `NET_RAW` and `NET_ADMIN` would let a container forge packets on the copy's private network, which A3's rule on the source IP address relies on not happening.
- MariaDB 11.4's own entrypoint, started as root with only the seven, set up its folder and stepped down to its own user.

Root with `writable_root` needs no further rule. Inside its container, root with the seven reaches only its own files. The risk that remains is a fault in Docker or the kernel, which the `root` report line states.

**Backups for a service.** A2.2 applies to every container alike. A PostgreSQL service uses `postgres`. A service that holds plain files, such as an object store, takes the default, and the report says that the platform cannot tell whether another kind of database is kept there. A database the platform cannot dump uses `none` with the owner's grant, `unbacked: [{ service, path, why }]`, and the report says in plain words that the platform does not back the folder up.

**How a service is wired.**
- **Its settings.** A service's `environment` may name one of the copy's declared settings as `${NAME}`, as `POSTGRES_PASSWORD` does above, and may name `${BACKBAR_PROXY_ADDRESS}` (A6). A service with its own image receives nothing else, so the mail and directory settings do not reach it. A service that runs the app's image receives the directory settings, but only the web service joins the copy's members network, so only the web service reaches the members endpoint (A10.5). <!-- CV-300 -->
- **Its storage.** A service with its own image mounts only its own `storage`, and never the app's.
- **A service that runs the app's image.** `image: app` names the app's own pinned image. Such a service mounts the app's storage at the same folders, and receives every setting the app receives, mail settings included when email is granted.

**PostgreSQL.** A PostgreSQL service under a read-only root needs the two `temp` folders above for its socket and its temporary files. It must set `POSTGRES_DB` to a plain name of at most 34 characters, `^[a-z_][a-z0-9_]{0,33}$`, that is not `postgres`, `template0` or `template1`. A restore into the default database fails while the server holds it. The 34-character cap leaves room for the temporary names that the backup's drill and restore give their databases, within PostgreSQL's 63 characters.

**Its health check.** A service's `health.command` has the form of `site.health.command`. A service whose image repository is exactly `postgres` may leave it out, and Machine then writes `[CMD, pg_isready, -q, -h, 127.0.0.1, -U, postgres]`. The `-U postgres` is needed because a container whose user has no entry in its password file otherwise never becomes healthy (tested by Machine's builder). That is a fixed rule for one named image, and Machine writes no other command of its own. Any other service may leave it out, and Docker then runs no check on it. The deploy waits for such a service to be running, and the report says "Docker does not check whether container db is healthy." No grant is needed, because the check guards only the deploy's wait.

**What a service is not.** A service runs continuously. A nightly job is a service whose own program waits for its time, and the platform has no scheduler.

**Keys.** A service has exactly these keys: `name` and `image`, which are required, and `command`, `storage`, `environment`, `memory`, `pids`, `init`, `health`, `relax` and `capabilities`, which are optional. `memory` defaults to the server's default, 256m, and above it needs the grant in A7. `pids` and `init` mean what `resources.pids` and `run.init` mean for the web service, and `health` may set `interval` and `start_period` as `site.health` does (A2.1). <!-- CV-433 CV-434 CV-435 --> `command` is a list of strings. A service with `image: app` may not declare `storage`, `relax` or `capabilities`, because it shares the app's.

**Images and pins.** A service's `image` in `backbar.yaml` is a repository and a tag, such as `postgres:16-alpine`, and never carries a digest. The decisions file pins each service's image by digest, as it pins the app's, and Renovate moves the pin. A service with `image: app` needs no pin of its own.

## A6. Settings the platform supplies

An app reads these if it needs them. An app may not declare them, and `run.environment` may not set them. `run.environment` and a service's `environment` may name `${BACKBAR_PROXY_ADDRESS}` only.

| Name | When | Value |
|---|---|---|
| `PORT` | Always | `site.port`, 8080 by default |
| `BACKBAR_PROXY_ADDRESS` | Always | The proxy's fixed IPv4 address on the copy's proxy network, such as `10.232.1.2`. An app trusts identity headers only from it (A3). Machine writes it as a literal value. |
| `PUBLIC_URL` | Always | This copy's own origin. This is the only way an app learns its origin. |
| `TZ` | Unless `run.environment` sets it | The server's time zone. An app that shows times in another zone sets `TZ` in `run.environment` to a zone name, such as `Australia/Perth`, which the schema checks against the form the server's own zone takes, `^[A-Za-z_]+(/[A-Za-z_+-]+)*$`, in at most 64 characters, and Machine then leaves the server's zone out, so the app's own value reaches it (tested by `test_the_container_settings_live_apps_use`). A service with its own image sets `TZ` in its `environment`. <!-- CV-437 --> |
| `SIGN_OUT_URL` | The app has a role route | `PUBLIC_URL` followed by `/_backbar/sign-out` |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `MAIL_FROM` | `email` is granted | The server's relay. The grant opens the relay, so the app does not list it under `outbound`. A service that runs the app's image receives these too; a service with its own image does not. |
| `GATEWAY_MEMBERS_URL` | `directory` is granted | `http://auth-members:8081`, the sign-in service's members endpoint, which the copy reaches on its own members network (A10.5). <!-- CV-081 --> |
| `GATEWAY_MEMBERS_TOKEN` | `directory` is granted | The copy's own token for the members endpoint. The administrator sets it in the copy's secrets, with the same value as `MEMBER_READER_TOKEN_<COPY>` in the sign-in service's secrets (A10.5), and the copy's `.env.example` names both. When the value is absent, the app runs without the directory. <!-- CV-174 --> |
| `VPS_EGRESS_PROXY` | The server enforces outbound access for this copy and `outbound` lists hosts | The egress proxy's IP address. Machine writes the copy's hosts into its compose file as the `scaffold-egress` marker, and the route renderer gives the copy an internal network, `<copy>_egress`, and a proxy of its own on it, which alone reaches the internet through the shared network `egress_out`. The renderer writes the proxies and networks to `.generated/caddy/egress.yml`, each proxy's configuration to `.generated/caddy/egress/<copy>.conf`, and each copy's subnet, which never moves, to `egress-subnets.tsv` (`docker/render-egress.py`). <!-- CV-245 CV-246 CV-247 CV-299 CV-305 CV-392 --> An app needs no setting to use the proxy: Machine maps each granted host name to the proxy in the container's hosts file, so any client reaches a granted host by its name, over HTTPS on 443 (read). The mail relay is reached the same way, and only when `email` is granted. Circuit's client reads this setting only to refuse every other private IP address. |

Machine supplies `PORT`, `PUBLIC_URL`, `TZ`, `BACKBAR_PROXY_ADDRESS`, `SIGN_OUT_URL` and `GATEWAY_MEMBERS_URL` through `platform_environment` in `scripts/server/render-backbar-compose.py`. The test `test_the_directory_gives_the_members_url_and_names_the_token` covers the directory setting. For an enforced copy with outbound hosts, `docker/render-egress.py` adds `VPS_EGRESS_PROXY` in `.generated/caddy/egress.yml`, tested by `test_existing_outbound_grants_still_apply`. For a copy with an email grant, Machine reads `mail_relay` from the server's host in `ansible/inventory.yml` (A8). It supplies `SMTP_HOST` and `SMTP_PORT` and routes mail to that name and port. The default firewall permits port 587. Port 465 needs separate server approval. The administrator sets the remaining values in the copy's secrets. Without a server relay, the copy's `.env.example` still lists all five settings and the grant adds no route. Version 1 has no `DIRECTORY_URL` and no `DIRECTORY_TOKEN`, which earlier drafts of this page named; the directory is the sign-in service's live members endpoint. <!-- CV-157 CV-158 --> The proxy sets the allowed framing ancestors in the platform policy (A2.5). An app can restrict them further. No setting passes the list to the app. Machine resolves a declared setting named as `${NAME}` itself, and no other value in a copy's files is read from the deploy's environment. A substituted value is never read again, so a `$` in it reaches the app unchanged (A2.1).

## A7. `backbar-decisions.yaml`

The tool normally leaves out `subdomain` to use the copy's name. To serve the server's own domain, write `subdomain: "@"` with the quotes. Only one site may use the apex. To check that claim, Machine reads the root Caddyfile and the site snippets in each app folder. Each existing site needs a top-level header. With an apex copy, write the site address directly. Use Caddy imports and heredocs only inside a site. The copy keeps its name for roles, storage and services. Its public URL, sign-out link and framing rules use the domain without a prefix. See the [apex example](examples/valid/apex.backbar-decisions.yaml). The bundled sign-in service returns a person to this site only when the server explicitly enables `ALLOW_APEX_REDIRECT` (A10.8). Check a sign-in and the return address before switching.

```yaml
backbar-decisions: 1
image: ghcr.io/backbar-dev/requests:main@sha256:4f1c…
subdomain: requests-north            # written by the tool; the default is the copy's name
# services: { db: postgres:16-alpine@sha256:… }   # one pin for each service, when the app has services (A5)

grants:
  data:     { class: personal, why: "requesters' names and work addresses" }
  public:
    - { path: /, methods: [GET], why: "the landing page" }
    - { path: /calendar/feeds/**, methods: [GET], why: "each requester's calendar feed" }
  webhooks: [{ path: /hooks/mail, methods: [POST], check: { header: X-Hook-Token }, why: "delivery receipts" }]
  readers:
    network: { networks: [ward-4], why: "the ward's wall display" }   # for the copy, not a route
  outbound: [{ host: api.bom.gov.au, why: "the forecast" }]
  browser:
    hosts: [{ host: cdn.jsdelivr.net, use: [script], why: "the charting library" }]
    inline_scripts: { why: "the vendor's widget" }
    framable: { copies: [frontdesk], why: "shown inside the front desk" }
  email:     { why: "tells a requester the request was answered" }
  directory: [{ group: volunteers, why: "the weekly roster email" }]
  max_body:  [{ path: /attachments/**, size: 20m, why: "photographs of a fault" }]
  resources: { memory: 512m, why: "the PDF export" }   # a service's ceiling: services: { db: 512m }
  # third_party: { why: "the vendor's own monitoring product" }   # a third-party product only (A4)
  # a service's relaxations and unbacked folders, when it has them (A5):
  # relax:    [{ service: search, relax: [writable_root], why: "the index writes beside its binary" },
  #            { relax: [root], capabilities: [CHOWN, SETUID, SETGID], why: "the image steps down to its own user" }]   # no service: the web service
  # unbacked: [{ service: mongo, path: /data/db, why: "the product's own export is kept elsewhere" }]

deploy: { strategy: recreate }     # optional, the default
```

This app declares no services, so its decisions file pins none. An app with services pins each one beside `image`, as `services: { db: postgres:16-alpine@sha256:… }`.

**The grant spellings that this example does not show.**
- Emergency cards: the ask is a role declared with `card: true` together with at least one route that carries `card_page`; `backbar.yaml` never writes `card` in `readers`. The grant is `readers: { card: { why } }`, beside or in place of `network`.
- Unrestricted network access: `outbound: { any: true, why }`, in place of the list of hosts.
- A third-party product's site-wide `max_body`: one `max_body` entry with `path: /**`.
- Third-party treatment: `third_party: { why }`, under `grants:` like every other grant. The grant covers the product's own browser policy and any `login: own` declaration.
- A `data` folder of the web service with `backup: none`: `unbacked: [{ service: app, path, why }]`. An `unbacked` grant always names its container, and `app` names the web service.
- A port for local publishers uses `loopback: { copy, port, why }`. This grant belongs to the server alone. The copy name must match the folder in `apps/`. The grant maps one TCP port from 1024 to 65535 on `127.0.0.1` to that copy's web port. See the [example](examples/valid/local-publishers.backbar-decisions.yaml). Only one copy on the server can have this grant. Connections from the host reach the web listener directly, outside sign-in. Use Docker 28 or newer and a stop-first deployment. Adding, changing or removing this grant is a widening change (A7.1).

**The grant rule.** For every ask in `backbar.yaml` that needs a grant, the decisions file repeats the key under `grants`, as an object with `why`, and as one entry per item for a list. An ask that is `true` in `backbar.yaml`, such as `inline_scripts`, therefore appears here as `{ why: … }`. That is the same key in its granted form, not a second meaning. Each grant that repeats an ask uses the ask's spelling. `data.class` is granted as `data`, and `browser.framable` as `framable` nested under `browser:`, which also names the copies that may frame the app. A public route or webhook is granted by its pattern exactly as `backbar.yaml` writes it, such as `/calendar/feeds/**`.

**What needs a grant.**
- Public routes and webhooks.
- Network readers, for the copy, naming the networks; and card readers.
- Outbound and browser hosts, inline script or style, and framing.
- Email and the directory.
- A data class above `none`. A copy whose `data.class` is `none` carries no data grant, and a `grants.data` with class `none` is refused as stale.
- A `max_body` above 10 MB, and memory above the server's default for the web service or for any service. A service's memory is granted as `resources: { services: { <name>: <memory size> }, why }`, beside or in place of `memory`.
- Third-party treatment.
- A port on the server's loopback address for one named copy.
- A container's `relax` and `capabilities`, and a `data` folder with `backup: none`, a Redis used only as a cache included (A2.2, A5).

**What needs no grant.** Role routes for people, storage, settings, `services` within the memory default, and `deploy.migration`. The report shows each role route, each folder and each container with its memory ceiling. The report has no line for a setting or for `deploy.migration`, and none for a route's `max_body`, `websocket` or `download`, even where a grant allows a larger body (A11).

**Checks on the two files.**
- Each grant names the methods or readers it allows, so that widening a public `GET` to a `POST` needs a new line.
- An ask without a grant holds the deploy, and the message names the missing line.
- A grant with no ask is refused as stale, except for the server's own `loopback` grant.
- A data grant's class equals the class that `backbar.yaml` declares. A grant of any other class, higher or lower, is refused.
- Both files are read as strict YAML. Unknown keys, duplicate keys, tags, anchors, aliases and merge keys are refused, at the check and again at the deploy.
- A second `relax` grant for one container is refused, and a grant's capabilities are compared with the ask as a set.

**Health information in an app that is not verified.** It needs `data: { class: health, why }` for that copy. The report shows it first, as "Holds health information without record-level checks", with the reason. A verified app needs the same grant, and its report line is an ordinary one.

**Who owns `deploy`.** The server owner chooses the deployment strategy in `backbar-decisions.yaml`. Machine places the web service and ordinary workers in `vps-noswap.slice`. The web service always stays out of swap (`web_no_swap`). The owner can place a named service such as a database in `vps-data.slice` with `deploy: { tiers: { db: data } }`. The schema refuses `app` as a service name. The check of the two files refuses any name that `backbar.yaml` does not declare (`SLICES` in `scripts/server/render-backbar-compose.py` and `ansible/roles/docker`). <!-- CV-436 --> The author declares only `migration` in the `deploy` block of `backbar.yaml`.

**What makes an app verified.** An image is verified when all of the following hold for its digest. Otherwise it is treated as connected.
- `gh attestation verify` on the image's digest succeeds with `--signer-workflow backbar-dev/circuit/.github/workflows/app-ci.yml` and `--predicate-type https://backbar.run/attestation/declaration/v1`;
- the signer workflow's ref is `refs/heads/main` or a release tag `refs/tags/v*`;
- the predicate's `label_sha256` equals the SHA-256 of the exact bytes of the image's `run.backbar.declaration` label;
- the label, read as JSON, equals the copy's `backbar.yaml`, read as data.

This is Circuit's format (read in Circuit's draft pull request #22; untested here). Verification happens in the server repository's CI, which runs the four checks above on each image digest it sees. Machine holds no GitHub token on a server, so the server does not check an attestation itself. A copy whose digest has passed CI's check is reported as verified. A digest that CI has not seen, such as one arriving by a routine change before CI has run on it, is recorded as connected until CI has checked it. Verification is a note in the report and never decides whether a deploy goes ahead.

**How a person comes to hold a role.** The sign-in service's administrator assigns roles to people or groups for each copy, because each copy is its own app there. Two copies of one image therefore have their own holders. Holding any role in a copy grants `user` in it. `user` may also be assigned on its own, for example to a group that holds every member of staff.

### A7.1 How a change is accepted: the two-signature rule

The server accepts a change under one of two signatures, according to what the change does.

**A routine change** is accepted under any signature the server trusts, including the automatic merge's (GitHub's web-flow key). A change is routine when, compared with the commit the server last accepted, all of the following hold:
- the only files that differ are `apps/<copy>/backbar-decisions.yaml` files that exist in both commits and, for each such copy, its rendered `apps/<copy>/docker-compose.yml`, when that file exists in both commits and three conditions hold. First, the tip's copy folder is byte for byte what the renderer produces from the tip's files, where the renderer is taken from root's mirror of the platform at the pin of the commit last accepted, and never from the tip. Second, the copy folder of the commit last accepted is likewise byte for byte that renderer's output from its own files, so that a change of renderer cannot reach a copy across two merges. Third, the render can be shown: without root's mirror, or with a link, a submodule or an unusual path under `apps/`, the change is widening;
- in each such file, the only values that differ are the digest after `@sha256:` in `image` and in the entries of `services`;
- the image's repository and tag in each changed value are unchanged, so the digest is a new build of an image already granted;
- the set of copies, and the set of services in each copy, are unchanged.

A new digest whose image label asks for more than the copy's grants is still held by the existing check at deploy, and the report names it (A1).

**A platform update** is accepted as it is today: a change that moves only the platform pin, with the values that travel with it, under any signature the server trusts, provided the platform commit passes the server's existing check on where it comes from.

**A widening change** is every other change. It includes a new copy, a removed copy, a grant added, changed or removed, a new tag or repository for an image, `subdomain`, `deploy`, `backbar-server.yaml`, secrets, and any other file in the server repository. A narrowing change, such as a revoked grant, is widening under this rule, because the server cannot judge intent from a diff.

A widening change is accepted only when a commit at or after it carries a good SSH signature from a key in `/etc/ssh/allowed_signers`, and every change after that commit is routine or a platform update. The signed commit may be the change itself, or an empty approval commit made on top of it. A signature from GitHub's web-flow key never accepts a widening change.

**How the server tells the two apart.** The server already verifies, as root, that every commit from the last accepted commit to the new tip carries a good signature from one of its two trust stores (`vps-release verify`, read). After that check, and before anything is exported:
1. Root compares the tree of the last accepted commit with the tree of the tip, using the classifier of the platform version the server last applied, read from root's own copy. A change can never bring the classifier that judges it.
2. When the difference is routine or a platform update, the deploy proceeds as it does today.
3. When it is widening, root looks for the newest commit in the range that verifies against `/etc/ssh/allowed_signers` alone and leaves only routine differences, or a platform update, between itself and the tip. If there is one, the deploy proceeds. If there is none, nothing from the range is deployed, the running release stays, and the administrator is told once through ntfy, with the change's summary from the report.
4. The commit accepted becomes the comparison point for the next change.

**What the administrator does.** When a change waits, the agent on the administrator's Mac runs `backbar approve`. The command shows the change in the report's words, then makes and pushes an empty approval commit signed with the administrator's SSH signing key, which macOS holds in the Keychain. No touch is needed.

**The key.** The key is the signing key that Machine's setup already makes on the Mac (`scripts/setup.sh signing`). It is listed, enrolled and replaced as Machine does today: the agent sets `deploy_allowed_signers` in the server's inventory and applies the deploy-user role through the admin account. A server whose `allowed_signers` is empty accepts no widening change.

**The limit.** The agent on the administrator's Mac can sign a widening change, because the key needs no touch. The rule therefore stops a compromise of GitHub, or of any account that can merge there, from widening a server. It does not stop the agent. It also does not stop such a compromise from replacing an app's code within the app's existing grants, because a routine change accepts any new digest of a granted repository and tag. The server's admin account is root and is outside the rule, as it is today.

## A8. `backbar-server.yaml`, the keys this definition uses

```yaml
backbar-server: 1
data: { class: personal }            # the highest class any app on this server may hold
defaults: { memory: 256m, pids: 128 }
mail_relay: email-smtp.ap-southeast-2.amazonaws.com:587
sign_in: { service: interlock, idle: 1h, absolute: 7d, role_change: 5m }
```

**Until the file exists.** Machine does not read `backbar-server.yaml` yet. Until Machine adds it (B16), each key keeps its present home in the server's inventory, such as `provision_data_class` for `data.class`, and Machine then moves each key into the file with a check that the two agree.

**Body sizes.** The server has no setting for `max_body`. A route's default is A3's `1m`, or `256k` for a webhook, on every server.

**The class rule.** An app that is not verified may hold at most `personal`, unless its copy has a health grant. This is a fixed rule with no setting.

**The server's ceiling wins.** A copy's health grant is refused on a server whose `data.class` is below `health`, because the ceiling records what the server was set up to hold.

**Networks.** The sign-in service lists the networks for network readers, in its own configuration. They do not appear here. Machine passes each copy's granted networks to the sign-in service in the roles manifest it already renders, and the sign-in service admits a network reader to a copy only from those networks.

## A9. What the proxy does

The renderer writes one site block for each copy. All of the block sits inside one `route`, so the refusals run first. The renderer writes `scaffold_gateway` as the variable the guards read.

**For every app, at the head of the site:**
- strip these request headers: the method overrides (`X-HTTP-Method-Override`, `X-HTTP-Method`, `X-Method-Override`); the path and request rewriting names (`X-Original-*`, `X-Rewrite-URL`, `X-Override-URL`, every `X-Forwarded-*` header, which the proxy then writes afresh as `X-Forwarded-For`, `X-Forwarded-Proto` and `X-Forwarded-Host`, `X-Host`, `X-Url-Scheme`, `Front-End-Https`, `X-Script-Name`, `X-Scheme`, `X-Envoy-*`, `X-Ingress-Path`, `Base-Url`, `X-Base-Url`, `X-Proxy-Url` and `HTTP2-Settings`); the client IP address names (`X-Real-IP`, `Forwarded`, `True-Client-IP`, `Client-IP`, `X-Client-IP`, `X-Cluster-Client-IP`, `CF-Connecting-IP`, `Fastly-Client-IP` and `X-ProxyUser-Ip`); the client-certificate names (`X-Client-Cert*`, `X-Ssl-*` and `Ssl-Client-*`); every header whose name begins `Remote-` (A3); every header whose name contains `_` or `.`, because CGI, WSGI and PHP give `Remote_User` and `Remote-User` the same variable; and the trusted-identity names that products and sign-in proxies ship with (`X-WEBAUTH-*`, `X-Forwarded-User`, `X-Forwarded-Email`, `X-Forwarded-Groups`, `X-Forwarded-Preferred-Username`, `X-Forwarded-Access-Token`, `X-Auth-*`, `X-Remote-*`, `X-Authenticated-*`, `X-Authentik-*`, `X-User*`, `X-Email`, `X-Proxy-User`, `X-Vouch-*`, `X-Pomerium-*`, `Cf-Access-*`, `X-Ms-Client-Principal*`, `X-Goog-Authenticated-*`, `X-Amzn-Oidc-*`, `X-Preferred-Username` and `X-Token-*`). The list cannot be complete, which is why A3 asks apps built for Backbar to ignore every other forwarding header;
- refuse with 400 a `Host` with any port but 443, beside `strict_sni_host`, so that the app's `Host` and `X-Forwarded-Host` name the copy's own host name (tested);
- refuse with 403 a request that carries `Service-Worker` for a script in the root folder, and delete `Service-Worker-Allowed` from every answer (A2.5);
- refuse with 400 a query key that decodes or normalises to `_method` (A3);
- reduce the client's `Connection` header to `Upgrade` on an upgrade request, and remove it otherwise, so that a client cannot name the gate's headers as hop-by-hop;
- refuse with 400 a path outside the app's list, and a dot segment <!-- CV-440 -->; on a third-party product, also an escape of an unreserved character or of a Unicode look-alike of an ASCII letter (A4);
- refuse with 403 an upgrade unless the joined value of every `Upgrade` line is exactly `websocket`, ignoring case, and its `Origin` is exactly the app's origin. A second line therefore fails the test, because Caddy forwards only the first (tested);
- set HSTS and `nosniff` on every response, whatever the app sends, and delete `Clear-Site-Data`. This rule is written first in the site, so the proxy's own refusals carry the headers too, and a `handle_errors` block sets the same headers on an error a handler returns, such as 413 for a body over `max_body` and 502 for an app that does not answer (tested). Caddy's answers before any handler runs, such as 421 and the 400 for a malformed request, still lack them;
- send any path whose decoded form begins `/_backbar`, in any ASCII case, to the sign-in service, with a body of at most 64 kB, before any declared route. Such a request first meets the refusals of a route for people below: the refusal of an unsafe method from another origin, and the refusals of an embedded or framed load, which on a framable copy let a same-site frame load through. The answer carries the site's headers, and for an app built for Backbar the copy's content security policy (A10.3);
- find the request's pattern against the raw request target, as A3 says: addresses first, then folders from the deepest, matching addresses with capitals, public routes, webhooks and openings by exact spelling and all other routes by class. Refuse with 404 any other spelling of a webhook or an address with capitals before trying a folder. Choose the route within the pattern by method and answer a wrong method 405. Where a pattern has a route with no method matcher, such as a product's `[any]`, that route is written last and the pattern has no 405 handler, because Caddy merges two handlers that have no matcher (round 15 break, N2; tested);
- answer an undeclared path through a gate that asks for a person: 404 to a holder of `user`, and sign-in to anyone else.

**One handler for each group of routes.** Routes with the same `who`, `readers`, `check`, `max_body`, `websocket`, `download` and `card_page` share one handler. The step that finds the request's pattern only records the group in a variable, and the group's handler then runs the steps below once for all its routes. A 300-route app with five roles therefore renders five gates, not 300 (tested: 91 MB at rest and 185 MB at the peak of a reload, against 280 MB and 548 MB with a handler for each route, at the same latency).

**In the handler of the request's group, in this order:**
- refuse with 403 an unsafe method whose `Origin` is present and not exactly the app's origin, or whose `Sec-Fetch-Site` is present and is not `same-origin` or `none`, unless the route is a webhook;
- unless the route is public, refuse with 403 another site's request that is not a navigation, another site's frame, object, embed or fenced-frame load, and a same-site object, embed or fenced-frame load; a same-site frame load is refused too unless the copy is a framable app built for Backbar, when the policy's `frame-ancestors` decides (A2.5). WebKit sends a same-site object or embed load as a frame load (`Sec-Fetch-Dest: iframe`), so in WebKit the same-site object and embed refusal holds only for a copy that is not framable, and on a framable copy `frame-ancestors` decides whether WebKit renders the load (tested in the round 12 break);
- cap the body at the route's `max_body`, so that a declared length above it is refused with 413;
- refuse an upgrade unless the route declares `websocket`, and on a third-party product, unless the part is not public;
- refuse a `platform` route with 403;
- check a webhook's secret at run time, so that an empty or missing secret refuses that route and the rest of the server still loads, then delete the check header;
- for a role route, ask the sign-in service (A10.2) and admit only a 2xx whose `Remote-Reader` the route lists. The renderer writes this gate itself in the copy's site (`gate` in `scripts/server/backbarproxy.py`), in place of the `role` guard and its `auth_gate_person` form that a hand-written snippet imports from the sign-in service's catalogue, so a network reader is admitted only on a route that names `network` and only from the copy's granted networks (A3, A7) <!-- CV-223 CV-313 CV-220 CV-409 -->. The gate passes passing a renewal of `__Host-backbar-session` to the browser. Any other 2xx is answered 403, and its body never reaches the browser (tested). Afterwards delete any of the service's headers that it did not send, rather than forward placeholder text;
- pass the request to the app.

Every guard sits inside a `route`, so that its steps run in the order written (tested).

**For every app, on the way back:**
- in every `Set-Cookie` the app sends, collapse white space around each `=` and `;`, blank a header that is not `token=value`, rename the cookie into `__Host-app-`, remove every `Domain`, `Path`, `Secure` and `Priority` attribute, and add `Path=/`, `Secure` and `Priority=Low`. Chromium evicts low-priority cookies first when one site's jar is full, so an app that sets hundreds of cookies no longer evicts the sign-in cookies (tested);
- in every request, pass the app only the cookies named `__Host-app-<token>`, under the names the app chose;
- on a route that allows an upgrade, delete every `Set-Cookie` from the app's 101 answer, because Caddy applies the rename to final responses only. A sign-in renewal that falls on a handshake is dropped too, and the next ordinary request carries it (tested in Chromium and WebKit).

These rules keep the app's own `Set-Cookie` headers to its host. A cookie that a page's script sets, and a `Set-Cookie` in a 103 response or a trailer, are beyond them. A10.3 makes the first harmless to the sign-in, and Chromium and WebKit store neither of the others (tested).

**For an app built for Backbar, additionally:**
- apply the content security policy built from `browser` together with any stricter restrictions the app supplies (A2.5). Strip reporting directives and remove `Content-Security-Policy-Report-Only`, `Report-To`, `Reporting-Endpoints` and `NEL` (A13.4).
- remove every `Access-Control-Allow-*` header and `Access-Control-Expose-Headers`;
- send download routes as attachments;
- delete the app's own `X-Frame-Options` (A2.5).

**For a third-party product, additionally:**
- add `X-Frame-Options: DENY` to every answer that carries no `X-Frame-Options` of its own, and to every error answer that the proxy gives (A2.5).

**For the whole server:** the global option `servers { strict_sni_host on }`, so that a request whose target names another host is refused with 421.

**The proxy's networks.** `edge` is Caddy's public network and `default` is the stack's own network; the link renderer reserves both names, with `egress_out`, so that no app defines a network of that name (`SCAFFOLD_NETS` in `docker/render-app-links.py`). <!-- CV-303 CV-304 --> Each copy has its own proxy network, which only Caddy and the copy's web service join. Machine gives it a fixed IPv4 subnet from a range of its own, outside the egress proxy's pool, refuses an overlap at render time, and leaves IPv6 off. Caddy has a fixed IP address below the network's dynamic range (`ip_range`), so Docker gives that address to no other container, and a container that asks for it is refused (tested). That address is the copy's `BACKBAR_PROXY_ADDRESS`.

**The access log.** The proxy's access log never records a webhook's check header. The renderer writes a `format filter` that deletes each copy's check headers from its site's log, with each name in Go's canonical form, a capital after each hyphen, because the log compares names exactly (tested). The log already omits `Cookie`, `Set-Cookie` and `Authorization`.

This excerpt shows an app with `/feed` public for `GET` and for `user` for `POST`, `/admin/**` for `admin`, and a public opening `/admin/help`. The owners come first, each recording its route's group, and the groups' handlers follow; the handler for `admin` is left out, and the cookie snippet is unchanged:

```caddy
		route {
		@o1 expression `{http.request.orig_uri}.matches("^/admin/help/?([?].*)?$")`
		handle @o1 {
			route {
				@o1r0 {
					method GET HEAD
				}
				handle @o1r0 {
					vars bb_g g0
				}
				handle {
					respond 405
				}
			}
		}
		@o2 expression `{http.request.orig_uri}.matches("^/[fF][eE][eE][dD]([.][^/?]*)?/?([?].*)?$") || {http.request.orig_uri}.matches("^/feed/?([?].*)?$")`
		handle @o2 {
			route {
				@o2r0 {
					method GET HEAD
					expression `{http.request.orig_uri}.matches("^/feed/?([?].*)?$")`
				}
				handle @o2r0 {
					vars bb_g g0
				}
				@o2r1 {
					method POST
					expression `{http.request.orig_uri}.matches("^/[fF][eE][eE][dD]([.][^/?]*)?/?([?].*)?$")`
				}
				handle @o2r1 {
					vars bb_g g1
				}
				handle {
					respond 405
				}
			}
		}
		@o3 expression `{http.request.orig_uri}.matches("^/[aA][dD][mM][iI][nN]([.][^/?]*/?|/[^?]*)?([?].*)?$")`
		handle @o3 {
			route {
				@o3r0 {
					method GET POST HEAD
				}
				handle @o3r0 {
					vars bb_g g2
				}
				handle {
					respond 405
				}
			}
		}
		}
		@bb_g0 vars bb_g g0
		handle @bb_g0 {
			route {
				respond @backbar_cross_site 403
				request_body {
					max_size 1MB
				}
				@g0up header Upgrade *
				respond @g0up 403
				reverse_proxy r2app:8080 {
					import strip_public
					import backbar_cookies_rename
					header_down Content-Security-Policy `(?i)(^|[;,])[[:space:]]*report-(uri|to)\b[^;,]*` "$1"
					header_down -Content-Security-Policy-Report-Only
					header_down -Report-To
					header_down -Reporting-Endpoints
					header_down -NEL
				}
			}
		}
		@bb_g1 vars bb_g g1
		handle @bb_g1 {
			route {
				respond @backbar_cross_site 403
				respond @backbar_embedded 403
				respond @backbar_framed_x 403
				respond @backbar_framed_s 403
				request_body {
					max_size 1MB
				}
				@g1up header Upgrade *
				respond @g1up 403
				import strip_client_identity
				reverse_proxy {vars.scaffold_gateway} {
					method GET
					rewrite /verify
					header_up X-Forwarded-Method {method}
					header_up X-Forwarded-Uri {uri}
					header_up X-Auth-App "requests"
					header_up X-Auth-Role "user"
					header_up X-Auth-Readers "person"
					header_up X-Auth-Require person
					@renewed {
						status 2xx
						header Set-Cookie __Host-backbar-session=*
						header Set-Cookie __Secure-vps_auth_session=*
						header Set-Cookie vps_auth_session=*
						header Remote-Reader person
					}
					handle_response @renewed {
						request_header Remote-User {http.reverse_proxy.header.Remote-User}
						# … the other five headers …
						header +Set-Cookie {http.reverse_proxy.header.Set-Cookie}
					}
					@allowed {
						status 2xx
						header Remote-Reader person
					}
					handle_response @allowed {
						request_header Remote-User {http.reverse_proxy.header.Remote-User}
					}
					@unlisted status 2xx
					handle_response @unlisted {
						respond 403
					}
				}
				request_header @backbar_unset0 -Remote-User
				header ?Cache-Control "private, no-store"
				reverse_proxy r2app:8080 {
					import strip_auth_cookie
					import backbar_cookies_rename
					header_down Content-Security-Policy `(?i)(^|[;,])[[:space:]]*report-(uri|to)\b[^;,]*` "$1"
					header_down -Content-Security-Policy-Report-Only
					header_down -Report-To
					header_down -Reporting-Endpoints
					header_down -NEL
				}
			}
		}
		# … the handler for admin, then the fallback …

(backbar_cookies_rename) {
	header_up Cookie "[ \t]*;[ \t]*" ";;"
	header_up Cookie "(^|;)<not __Host-app->(;|$)" "${1}${2}"
	header_up Cookie "(^|;)__Host-app-(?:[<token>]*(?:[^<token>=;][^;]*)?|=[^;]*)(;|$)" "${1}${2}"
	header_up Cookie "(^|;)__Host-app-" "${1}"
	header_up Cookie ";+" "; "
	header_up Cookie "^[; ]+|[; ]+$" ""
	header_down Set-Cookie "[ \t\f\v]*([=;])[ \t\f\v]*" "${1}"
	header_down Set-Cookie "^(?:[<token>]*(?:[^<token>=].*)?|=.*)$" ""
	header_down Set-Cookie "^([<token>]+)=" "__Host-app-${1}="
	header_down Set-Cookie ";" ";;"
	header_down Set-Cookie "(?i);(?:domain|path|secure|priority)(=[^;]*)?(;|$)" "${2}"
	header_down Set-Cookie ";+" ";"
	header_down Set-Cookie ";$" ""
	header_down Set-Cookie "^(.+)$" "${1}; Path=/; Secure; Priority=Low"
}
```

`<token>` stands for the cookie-name characters ``!#$%&'*+.^_`|~0-9A-Za-z-``, and `<not __Host-app->` for an RE2 alternation that matches a cookie fragment not beginning with that prefix. The separators are doubled first so that each fragment carries its own `;` on both sides, which lets RE2 remove adjacent fragments in one pass without lookahead (tested). The two renewal names after `__Host-backbar-session` are Interlock's current cookies, and the renderer drops them once Interlock's per-host cookie ships. A hand-written snippet imports `strip_auth_cookie`, which deletes the domain-wide session cookie before the app; a copy's site keeps the same import until the per-host cookie replaces the domain-wide one (A10.3). <!-- CV-227 CV-319 -->

## A10. The sign-in contract

This contract is what any sign-in service must do for the platform. It stands alone. The bundled sign-in service is one implementation of it, and a server may install another that passes the conformance suite in A10.7.

### A10.1 What the proxy holds, and what the service holds

The proxy holds every rule it can hold by itself: the path, method, size, origin, upgrade, cookie and header rules in A9. The service holds who a person is, which roles they hold, their sessions, and the optional extensions it declares.

### A10.2 The question on every guarded request

The proxy sends `GET /verify` to the service, after deleting any client copies of the headers below. The request carries:
- the browser's `Cookie` header, and `X-Forwarded-Host`, which the proxy writes from the original `Host` and which the service reads as the app host (Interlock's `internal/server/admission.go`); <!-- CV-050 -->
- `X-Forwarded-Method`, `X-Forwarded-Uri` and `X-Forwarded-Proto`, and the client's IP address as the rightmost `X-Forwarded-For`;
- `X-Auth-App`, the copy's name, and `X-Auth-Role`;
- `X-Auth-Readers`, the kinds of reader the route admits, such as `person,network`; <!-- CV-046 -->
- `X-Auth-Require: person`, when the route admits people only.

A request without `X-Auth-Readers` admits people only. The proxy always sends it: each route's gate writes it, and the fallback sends `person`.

The service answers in one of these ways.
- **2xx admits the request**, and only when it carries `Remote-Reader` naming one of the kinds in `X-Auth-Readers`. The answer carries `Remote-User`, `Remote-Email`, `Remote-Roles` (every role the reader holds in this copy) and `Remote-Reader` (`person`, `network` or `card`), with the values A3 gives for each kind. It may also carry `Remote-Assertion`, a signed statement of the same identity. That header is optional, and no app is required to check it, because every app takes identity only from the proxy's fixed IP address (A3). It may carry one `Set-Cookie` that renews `__Host-backbar-session`, which the proxy passes to the browser. A 2xx without `Remote-Reader`, or with another kind, is a refusal (tested).
- A request with no session, from a reader the route does not admit, is sent to sign in, as a stranger is. A reader who has a session of a kind the route does not admit, such as a card or a signed-in person, is refused with 403 or the service's denied page and is never sent to sign in, because the hand-off would loop.
- **A 302 or a 403** sends a person with no session to sign in, or tells a signed-in person without the role that they lack it. The request must not reach the app, and the redirect must not loop. "Sent to sign in" means a 302 to `/_backbar/start?rd=<path>` on the same host, and nothing else, because only that path sets the state cookie that step 4 of A10.3 checks. <!-- CV-083 --> Interlock today sends a stranger to `/login` at its own sign-in host, named by its setting `AUTH_PUBLIC_URL`; the hand-off through `/_backbar/start` replaces that redirect, a signed-in person is handed on without a prompt, and the sign-in page itself is unchanged. <!-- CV-095 CV-135 -->
- **503** means the service cannot read its role data. The proxy relays it. Interlock sends `Retry-After: 60` with that answer (`renderUnavailable` in `internal/server/app_roles_signin.go`), and `Retry-After: 30` with the 503 it gives while its sign-in pages are too busy to serve (`internal/server/render_slots.go`). <!-- CV-001 CV-036 -->
- **Any other answer, or none,** is a refusal.

The proxy relays every answer other than 2xx to the browser exactly as it is, cookies included.

`Remote-User` is stable. For a person it is an opaque key without a colon, such as `u_` followed by 26 random base32 characters, which the service issues when it creates the account. The service never changes it and never gives it to another account. The service keeps the email address and key of each deleted account, and gives an account created later for the same email address a new key, unless the service's administrator confirms that it is the same person. A card's value begins `card:`, and a network reader's is empty (A3).

### A10.3 The sign-in cookie on each app host

Each app host holds its own sign-in cookie, `__Host-backbar-session` <!-- CV-004 -->, with `Secure`, `HttpOnly`, `Path=/`, `SameSite=Lax`, `Priority=High`, `Max-Age` equal to `sign_in.idle`, or for a kept session the time left until its absolute expiry (A10.4), and no `Domain`. The sign-in host's own session cookie is also a host-only cookie whose name begins `__Host-`. No session cookie is ever set with a `Domain`, so a cookie that a page's script sets on the parent domain is never read as a session (tested in Chromium and WebKit, against the stand-in's per-host mode). The service compares cookie names exactly, with case. The proxy sends `/_backbar` and everything under `/_backbar/` on every app host to the service, before any route the app declares. The service answers these paths, and 404 for any other path under the prefix. The service refuses framing on every answer at the sign-in host, and on every answer under `/_backbar/` on every app host, with `X-Frame-Options: DENY` and `frame-ancestors 'none'`, so that neither the sign-in host nor the hand-off can be framed (A2.5). The proxy's refusals under `/_backbar/` follow the copy's own (A9). On a copy that is not framable they already refuse every frame load. On a framable copy a same-site frame load passes the proxy, and the copy's policy, where the proxy writes one, admits the copies granted to frame it, so the service's own refusal decides. Interlock sets both headers on every response in `securityHeaders` (`internal/server/server.go` at 0530404), and its standard-build test checks them on the sign-in pages.

1. **Start.** A person with no cookie on the app host is sent to `/_backbar/start?rd=<path>`, where `rd` is the return path on the app host. The service sets `__Host-backbar-state` <!-- CV-005 -->, a random value that lasts five minutes, and keeps the return path until step 4. The service then sends the person to the sign-in host with two query parameters: `rd`, which in this hand-off is the app's origin, exactly `https://<app host>` with no path, and `state`, a hash of the state. The path at the sign-in host is the service's choice. The service may add the hints `rqr`, `rqd` and `rhd`, which the sign-in host may use for its pages. Only `rd` and `state` decide where the person goes and who they are signed in as.
2. **Sign in.** The sign-in host signs the person in, or finds that they already are. It refuses an origin in `rd` that is not the origin of one of this server's app hosts.
3. **The code.** The sign-in host sends the person to `/_backbar/session?code=…` <!-- CV-082 -->. The code works once, lasts a minute, and is bound to the state hash, the app host and one server-side session.
4. **Issue.** The service accepts the code only when the browser's state cookie matches the hash and the `Host` matches the app host. It then sets `__Host-backbar-session`, which points to the same server-side session, clears the state cookie, and sends the person to the return path. A valid return path begins with a single `/` that is not followed by `/` or `\`, after one round of decoding. In the return path, before and after decoding, control characters and white space are refused. The service therefore refuses `//evil.example`, `/\evil.example`, `/%2F%2Fevil.example`, `/%09/evil.example` and `/%0A/evil.example`, and sends the person to `/`.
5. **Sign-out.** The only sign-out the platform offers is a same-origin `POST` to `/_backbar/sign-out` at the app's own host <!-- CV-107 -->. It ends the server-side session whether or not the sign-in host's own cookie has lapsed, so every app host's cookie that points to the session stops working. A `GET`, or a `POST` from another origin, is refused.

A request that carries the cookie's name twice has no session. A cookie issued for one app host is refused on another.

**What these steps replace.** Interlock today sets one session cookie for the whole domain, `__Secure-vps_auth_session`, with the `Domain` its setting `COOKIE_DOMAIN` names, and its state cookie `__Host-vps_auth_state` at the sign-in host; `COOKIE_INSECURE` leaves the prefixes off on a server without TLS (`internal/session/session.go`). <!-- CV-014 CV-015 CV-143 CV-144 --> The per-host cookie of steps 1 to 4 replaces the domain-wide cookie, so a cookie read on one app host is never sent to another, and a signed-in person is still handed on without a prompt. Interlock today also signs a person out at `GET /logout` and `POST /logout` at its own host. <!-- CV-097 CV-116 --> Step 5's `POST` replaces both, so another site cannot sign a person out, and each app's sign-out link becomes a button that posts, one click as before. The two live apps whose sign-out links call `GET /logout`, a kanban product and a database app, change those links in the release that makes the switch; otherwise their sign-out would stop working.

**The sign-out mark.** At sign-out the service also sets a mark, `__Secure-vps_signed_out`, for the whole domain, which carries only the time and no credential, and lasts 30 days. It is the one cookie a page's script may read: a site that keeps staff pages for use offline, such as a homepage on a shared computer, clears those pages and its list of recently viewed pages when it sees a mark newer than what it saved (`MarkSignedOut` in Interlock's `internal/session/session.go`). The per-host session cookie does not replace it, because it signs nobody in. <!-- CV-016 -->

**Renewal.** The service renews `__Host-backbar-session` on the first admitted request after half of `sign_in.idle` has passed since the cookie was set or last renewed, and at no other time. The renewal is one `Set-Cookie` with the attributes above. The service never renews a kept session's cookie, because its `Max-Age` already reaches the absolute expiry.

### A10.4 Lifetimes, role changes and the second factor

- **Sessions.** The service enforces the idle and absolute limits in `backbar-server.yaml` (`sign_in.idle` and `sign_in.absolute`). A kept session has the absolute limit alone. Interlock reads them as its own settings: `SESSION_TTL` is `sign_in.idle` (default one hour), `SESSION_RENEW_AFTER` is half of it (default 30 minutes), `SESSION_MAX_AGE` is `sign_in.absolute`, and `SESSION_REMEMBER_TTL` is the life of a kept session, which under the rule below is `sign_in.absolute` too (`internal/config/config.go`). Until Machine reads `backbar-server.yaml` (A8), the administrator sets these four in the sign-in service's secrets, and Machine then renders them from `sign_in`. <!-- CV-191 CV-192 CV-193 CV-195 -->
- **Role changes.** A removed role is refused within `sign_in.role_change`, which defaults to five minutes.
- **The second factor.** On a server whose `data.class` is `health`, the service must declare the feature `second-factor`, require a second factor at sign-in, and end an administrator's elevated access a fixed time after the last second factor. Machine refuses a health-class server whose service does not declare the feature. The time limit on elevated access is not a conformance case, because administration is the service's own interface, which this contract does not define; the service states it, and the report marks it S. Which second factor a health-class server requires awaits the owner (B9).
- **Keep me signed in.** The sign-in host offers a box, "Keep me signed in", at sign-in. A session signed in with the box ticked is a kept session. A kept session ignores `sign_in.idle` and lasts until `sign_in.absolute` after sign-in, unless the person signs out. A session signed in with the box unticked keeps the idle limit. A sign-in made in a phone's own browser with a passkey held on that phone, away from every listed network, is kept as though the box were ticked; a phone held up to another computer does not count. A guest is a person who signs in with an address to which the service's administrator has given no role in any copy, whether directly, through a group or through the address's domain, and whom the service admits only where the administrator has given a copy's `user` role to guests. A guest's session is never kept. On a server whose `data.class` is `health`, the sign-in host offers no box, the service ignores a submitted choice to stay signed in, and every session keeps the idle limit. Each app host's cookie for a kept session has a `Max-Age` equal to the time left until the session's absolute expiry, and the service never renews it (owner, 17 December 2026).

**How a service declares a feature.** <!-- CV-091 --> The service answers `GET /features` at the host and port where it answers `/verify` with JSON `{"backbar-sign-in": 1, "features": [...]}`, naming any of `network-readers`, `cards`, `directory` and `second-factor`. Machine asks at each deploy, and the conformance suite asks before its cases.

### A10.5 Optional extensions

Network readers, break-glass cards and the directory are optional extensions that a service declares. Where the service lacks one, the app still runs, and a route that needed the extension admits people only. Every text Machine writes into the roles manifest has A2.6's text form, so a label cannot add a line or a field.

- **Network readers.** Machine writes each copy's granted networks into the roles manifest, one line for each copy, with one tab between fields: `@network-grant`, the copy's name, and the networks separated by commas (`manifest` in `scripts/server/backbarproxy.py`). <!-- CV-270 CV-063 --> Interlock at the commit Machine pins logs the line and skips it, and never reads `X-Auth-Readers`, so the grant is not enforced today. A route that names `network` admits any network that holds the route's role, whether or not the copy holds a grant for that network (`byNetwork` in Interlock's `internal/policy/policy.go`). The switch requires the service to enforce each grant for the same copy and pages (A13.1). <!-- CV-063 --> <!-- CV-072 CV-075 CV-176 --> The service never admits a network reader when the proxy sent `X-Auth-Require: person` (`internal/server/verify.go`). Once Interlock enforces the grant, the service will admit a network reader to a copy only from a network granted to that copy, whatever roles its administrator has given the network.
- **Cards.** Machine writes each card role into the roles manifest, one line for each role, with one tab between fields: `@card-may-hold`, the copy's name, and the role. The service treats a card role as an ordinary role, which its administrator gives to people, and which an emergency card may also hold. <!-- CV-057 CV-264 --> A route for a card role admits only the role's holders, a card included. A card never holds `user`. A route must name `card` in `X-Auth-Readers` to admit a card. The card's declared role then opens routes for that role and routes for `user` in the same copy (A3). The latter accept any role in that copy. A card's session lasts `BREAKGLASS_SESSION_TTL`, eight hours by default, and each use of a card is emailed to the service's administrators and, when an administrator has set a webhook on the service's Settings page, posted to it, so that every use of break glass is seen. The service waits at most `BREAKGLASS_WEBHOOK_TIMEOUT`, five seconds by default, for the webhook (`internal/config/config.go`, `internal/server/breakglass.go`). <!-- CV-141 CV-142 --> Machine names `card` on the routes of a card role, and on `user` routes, in an app that declares card pages (A3).
- **The directory.** The directory is the sign-in service's members endpoint, which lets an app read who is in a group when nobody is signed in, for example to send a weekly email to the volunteers. The app keeps no copy of the list, so membership stays in the sign-in service. <!-- CV-003 -->
  - **What Machine writes.** For each copy granted the directory, Machine writes the marker `# scaffold-members: <groups> -- granted in backbar-decisions.yaml` at the head of the copy's snippet (`site` in `scripts/server/backbarproxy.py`). A product's board list travels with the server as a separate file (A13.3). <!-- CV-231 --> From the `scaffold-members` marker the route renderer writes one `<copy><TAB><group>` line for each granted group into `.generated/caddy/member-readers.tsv`, which the sign-in service reads as `MEMBER_READERS_FILE` (`docker/render-caddy-routes.sh`, tested by `test_a_directory_grant_renders_the_live_member_feed`). The renderer writes the file with its header alone when no copy reads members, so the service's mount always names a file. <!-- CV-294 --> <!-- CV-248 --> <!-- CV-173 --> A copy whose sites belong to a second sign-in service reads from that service, and its line is written to that service's own `member-readers.tsv`. The roles manifest holds no directory line: version 1 has no `@directory-grant`, which earlier drafts of this page named. <!-- CV-061 CV-268 -->
  - **The network.** The renderer gives each such copy an internal network, `<copy>_members`, which only the copy's web service and the sign-in service join. On that network the sign-in service answers as `auth-members`, and binds its members listener, port 8081, to those addresses alone, so the copy reaches `http://auth-members:8081` and nothing else of the service, and no other app reaches the endpoint. Caddy never proxies the port, and no compose file publishes it (Interlock's `MembersHandler`, tested by `TestMembersAreNotServedOnThePublicListener`). <!-- CV-300 -->
  - **The token.** Each copy has its own bearer token. The administrator generates it, sets it as `MEMBER_READER_TOKEN_<COPY>` in the sign-in service's secrets, where `<COPY>` is the copy's name in capitals with `-` written as `_`, and sets the same value as `GATEWAY_MEMBERS_TOKEN` in the copy's secrets. The service refuses a token shorter than 32 characters, one with eight or fewer different characters, one that another app also holds, and one equal to any other secret the service holds, and lists the copy on its App feeds page as not usable until the token is fixed (`fileMemberReaders`, tested by `TestMemberReadersWeakTokens`). <!-- CV-174 --> A token is replaced without a gap through `MEMBER_READER_TOKEN_<COPY>_NEXT`, which the service accepts beside the current token until the administrator moves the new token into place (tested by `TestMemberReaderNextTokens`). <!-- CV-175 -->
  - **The administrator's approval.** The groups in `member-readers.tsv` are what the owner has granted. The sign-in service serves a copy's group only once its own administrator has also started that feed on the App feeds page (`GET /admin/app-feeds`, `POST /admin/member-readers/approve`). Until then, and after the administrator stops the feed (`POST /admin/member-readers/withdraw`), a read of the group receives the same 403 as a group the copy may not read, and is not recorded. Each start and stop is recorded in the service's admin log and emailed to the other administrators. A group that leaves the file loses its approval at the service's next start, so a group granted again needs approval again (`MemberReaderApproved`, tested by `TestMembersFileReadsNeedApproval` and `TestStaleReaderApprovalsClearedAtStart`). <!-- CV-085 --> <!-- CV-111 --> <!-- CV-112 -->
  - **The answer.** The copy asks `GET <GATEWAY_MEMBERS_URL>/v1/groups/<group>/members` with `Authorization: Bearer <token>`. <!-- CV-081 --> <!-- CV-019 --> The service answers 200 with `{"group", "members", "as_of"}`, where `members` lists the email addresses of the group's own members and, through includes, of every group it includes, as a session holds them at sign-in. Only staff are listed: a guest member, an address whose access is suspended and a held feed change that has not been applied are left out (`handleGroupMembers`, tested by `TestMembersEndpointAnswersOnlyTheAppsOwnGroups`). <!-- CV-003 --> A request without a valid token receives 401 with `WWW-Authenticate: Bearer realm="members"`. <!-- CV-043 --> A group the copy may not read, a group not yet approved and a group that does not exist receive the same 403, so a copy cannot learn which groups exist. A trusted organisation, which admits everyone at its domains and has no member list, receives 409; a method other than `GET` receives 405; more than 120 reads a minute from one copy receive 429; and a request from outside the server's private networks, or one that carries a forwarding header, receives 403 (tested by `TestMembersEndpointRefusals`). Each read is recorded, one row for each copy, group, caller address and hour, and the App feeds page lists the reads of the last 30 days (tested by `TestMembersReadsAreAudited`).
  - **Groups that a feed fills.** The groups an app reads are often filled by another app, such as a roster that lists the senior staff. The sign-in service's administrator names each such group and the address of its feed in the service's own settings, `GROUP_FEEDS`, with the feed's bearer token in `GROUP_FEED_TOKEN_<GROUP>` (`parseGroupFeeds`, tested by `TestParseGroupFeeds`). <!-- CV-163 --> <!-- CV-168 --> The service fetches each feed every hour over HTTPS, with the token, and replaces the group's members with the feed's list. A failed fetch, an empty list, or a change that adds more than a quarter of the group (at least five) or removes more than a quarter (at least two) keeps the current members and holds the change for an administrator, who accepts it, keeps the current members, or fetches the feed again on the Groups page (`POST /admin/groups/<name>/keep`, `POST /admin/groups/<name>/sync`; tested by `TestFeedLargeChangesAreHeldUntilAccepted` and `TestKeepCurrentMembers`). <!-- CV-109 --> <!-- CV-110 --> With `GROUP_FEED_AUTO_APPLY_AFTER`, a held change applies itself once it has waited that long unchanged, and a group named in `GROUP_FEED_ROTATING` may change over wholesale, as trainees do, after the same wait (tested by `TestHeldChangeAppliesAfterTheWait` and `TestARotatingGroupChangesOverAfterTheWait`). <!-- CV-166 --> <!-- CV-167 --> With `GROUP_FEED_ALERT_URL`, the service posts a notice to that address, such as an ntfy topic, when a feed fails or holds a change and when it applies one by itself; the notice carries a `Title` header and, with `GROUP_FEED_ALERT_TOKEN`, a bearer token (`postFeedAlert`, tested by `TestFeedAlertToken` and `TestFeedAppliedChangesAreAnnounced`). <!-- CV-165 --> <!-- CV-164 --> <!-- CV-042 --> These settings are the sign-in service's own, and `backbar.yaml` does not name them. An app that serves a feed declares the feed's address as a public route, which the owner grants as any other, and checks the bearer token itself; the service fetches the feed through the proxy at the app's public host (docs/07-auth.md). <!-- CV-307 -->

### A10.6 The client's IP address

The service reads a reader's IP address only from the last value of the last `X-Forwarded-For` line, which the proxy writes. A request with no `X-Forwarded-For` has no IP address, and the service admits it from no network; it never falls back to the connection's IP address, which is the proxy's. It ignores `X-Real-IP`, `Forwarded`, `True-Client-IP`, `Client-IP`, `X-Client-IP`, `X-Cluster-Client-IP`, `CF-Connecting-IP` and `Fastly-Client-IP`.

### A10.7 The conformance suite

Each case fails for a service that lacks the property. The suite's fixture declares a card role in its app `board`, and every card that a case scans holds that role; no case scans a card for `user`.

1. A holder is admitted with the four headers, and `Remote-Roles` lists all of the reader's roles in the copy.
2. A person without the role never reaches the app, and is not looped.
3. A stranger is sent to sign in: a 302 to `/_backbar/start` on the same host.
4. Two session cookies of one name mean no session.
5. A renewal carries exactly one cookie with the required attributes, `Priority=High` included, and the next request is admitted. The case waits half of `sign_in.idle` and a margin, then expects the renewal on the next admitted request.
6. A cookie issued for one app host is refused on another.
7. An origin in the hand-off's `rd` that is not the origin of one of this server's app hosts is refused.
8. A code without the matching state cookie is refused.
9. A sign-out at one app host ends the session at every app host.
10. The idle and absolute limits hold. A kept session outlasts `sign_in.idle` without use and ends at `sign_in.absolute`, and its cookie's `Max-Age` is the time left until that expiry. On a health-class server, a submitted choice to stay signed in leaves the idle limit in force.
11. A removed role is refused within the bound.
12. A forged `Remote-*` header never reaches the app.
13. On a health-class server, the service requires a second factor.
14. An answer other than 2xx reaches the browser with its cookies.
15. On an app host whose app declares `/**`, each `/_backbar/` path is answered by the service and never reaches the app.
16. On a service without network readers, a request from a listed network to a network-reader route is sent to sign in, and is neither admitted nor answered with an error.
17. A network that holds the copy's role but is not granted to the copy is refused.
18. A request with `X-Auth-Require: person` is never admitted by network or card.
19. A request with no `X-Forwarded-For` is admitted from no network. A forged `X-Forwarded-For`, `X-Real-IP`, `Forwarded`, `True-Client-IP`, `Client-IP`, `X-Client-IP`, `X-Cluster-Client-IP`, `CF-Connecting-IP` or `Fastly-Client-IP` does not change the network a reader is judged by.
20. A session cookie that a page sets with `Domain` on the parent domain admits nobody, at an app host or at the sign-in host.
21. A return path in `/_backbar/start?rd=` of `//evil.example`, `/\evil.example`, `/%2F%2Fevil.example`, `/%09/evil.example` or `/%0A/evil.example` sends the person to a path on the app's own host.
22. A `GET`, or a cross-origin `POST`, to `/_backbar/sign-out` ends no session. As its control, a same-origin `POST` in the same run does end the session, so that a service with no sign-out fails the case.
23. `__host-backbar-session` or `__HOST-backbar-session` beside the real cookie neither admits nor counts as a second session cookie.
24. A card, or a signed-in person, on a route whose `X-Auth-Readers` omits its kind is refused with 403 or the service's denied page, and is never sent to `/_backbar/start`. A network reader with no session on such a route is sent to sign in. Every 2xx carries a `Remote-Reader` from that list.
25. A person's `Remote-User` contains no colon and differs from `Remote-Email`, and an account deleted and created again for the same email address arrives with a new key.
26. A request without `X-Auth-Readers` admits no network reader and no card.
27. Every answer at the sign-in host, its sign-in pages and its error pages included, and every answer under `/_backbar/` on an app host, carries `X-Frame-Options: DENY` and a `Content-Security-Policy` with `frame-ancestors 'none'`.
28. On a service that offers the directory, a copy's own token at `http://auth-members:8081/v1/groups/<group>/members` returns the staff members of a group that `MEMBER_READERS_FILE` lists for the copy and that the service's administrator has approved. A group not listed for the copy, a listed group not yet approved, another copy's token and a request without a token return no member.
29. On a service that offers cards, a route for the fixture's card role admits a person who holds that role and a card that holds it. The route refuses a person who holds only `user` or another role. The service makes no card for `user`.

### A10.8 What Machine gives the bundled sign-in service

The contract above is what any sign-in service must do. The bundled service, Interlock, also reads these settings and files, which Machine and the server repository give it, and a service that replaces it may ignore them.

- **Its address and domain.** `DOMAIN` is the server's domain, from the server's `.env`, which the service uses for its own host names. <!-- CV-160 --> `LISTEN_ADDR` is where the service answers `/verify` and its pages, `:8080` by default, and the proxy reaches it at the address that `scaffold_gateway` holds, `auth:8080` for the first service (A9). <!-- CV-170 --> `ALLOW_APEX_REDIRECT` lets the service return a person to the bare domain, for a server that serves a site there (`internal/config/config.go`). <!-- CV-133 -->
- **The roles manifest.** Machine renders `.generated/caddy/app-roles.tsv` (`docker/render-app-roles.sh`), and the service reads it read-only as `APP_ROLES_FILE`. <!-- CV-134 CV-240 --> For every app, a copy included, the manifest holds one line for each role, `<app> <role> <label> <hosts>`, an `@label` line with the app's title and an `@source` line naming the snippet it came from, so that the service's Apps page lists each app and its roles. <!-- CV-062 CV-269 CV-068 CV-273 --> For a copy, Machine writes an `@path` line only for each card page, because the proxy, not the manifest, decides which paths need which role (`manifest` in `scripts/server/backbarproxy.py`); a hand-written snippet also gives `@path` lines for its guarded paths and `@open` lines for the paths it opens by design, with the reason. <!-- CV-065 CV-272 CV-064 CV-271 --> When the catalogue `apps/auth/auth.caddy` declares a guard contract on its first line, the manifest opens with `@contract` and that number, and the service compares it with the contracts it accepts, warning under `GUARD_CONTRACT=warn`, the default, and refusing the deploy's check under `enforce`. <!-- CV-060 CV-267 CV-169 -->
- **The route table.** Machine renders `.generated/caddy/route-access.tsv`, one line for each host with a kind, `roles` or `public`, and a value, and the service reads it as `ROUTE_ACCESS_FILE` for the "who can reach what" table on its admin pages. The deploy's probes and the DNS check read the same file for the list of site hosts (`docker/render-caddy-routes.sh`). <!-- CV-189 CV-250 -->
- **Its health and the deploy's checks.** The service answers `GET /healthz` with 200 and `ok`, and its container's health check runs `/app -healthcheck` (Interlock's `handleHealthz`). <!-- CV-092 --> Its compose file carries the label `vps-scaffold.deploy.precheck: "-check-config"`, so the deploy checks the new image's settings before it replaces the running service, and leaves the running service in place when the check finds a problem (docs/04-server-repo.md, "A pre-deploy check"). <!-- CV-263 --> After each switch of containers, the deploy runs `/app -smoke-session` inside the service's container, which asks the service over loopback for a session that lasts two minutes, admits nobody and is never shown on a page, and then shows that a guarded route refuses it (Interlock's `internal/server/smoke.go`). <!-- CV-080 -->

## A11. The report

For each copy, the report lists what the app can do, one line each, in plain words, marked E, S or A. The report names the web service `web`, where the decisions file names it `app` (A7), and every other container by its service's name. Version 1 does not reserve `web` as a service's name, so in a copy that declares a service named `web`, the report gives two containers that name, and the owner cannot tell their lines apart. It never says less than the app can do, except in three respects that have no line in version 1: a route's `max_body`, granted or not, and whether a route takes WebSockets (`websocket`) or is sent as a download (`download`). Otherwise a coarse statement is used where a fine one cannot be known, and a line states what a container can reach, not only the name of what it was granted.

| Subject | Line | Mark |
|---|---|---|
| A widening change waiting for the administrator's key | "A change is waiting for your approval: adds the app …; grants …. Nothing in it is live yet.", shown first for the whole server | E |
| No administrator key | "No administrator signing key is listed, so this server accepts no new app, grant or setting.", shown first for the whole server | E |
| Health information in an app that is not verified | "Holds health information without record-level checks. Reason: …", shown first | E for the grant |
| A feature the app depends on is missing | "Running without network readers, which it depends on. Readers on the ward network are shown the sign-in page at: /board." The same form serves cards and the directory. Shown at the top of the app's section. | E |
| Nothing kept | "Container cache keeps nothing between restarts.", for a container on the list of database engines with no `data` folder | E |
| Data not backed up | "The platform does not back up /data/db of container mongo. Reason: …", shown at the top of the app's section | E |
| A product that trusts headers from every container | "Every container of this copy can sign in to the product as any person.", shown at the top of the app's section | A |
| Data class | "Holds personal information." On a demonstration server whose class is public, the server owner may state that one copy holds only fictional records, which a hand-written app's snippet does with `# scaffold-data-fictional: personal -- <reason>`; the copy is then admitted, and the image's own class is still reported as it is (`scripts/server/check-app-declarations.py`). The statement never admits health information. <!-- CV-281 --> | E |
| Who may reach it | Each route with its role and methods, or the whole-site rule for a third-party product | E |
| Where identity comes from | "The app accepts the sign-in only from the proxy at 10.232.1.2." | E for a verified app; A for a connected app and a product, whose own code or setting makes the check |
| Within the site | "Decides its own access within the site." (third-party products); "Who may read each record is not checked." (connected apps) | A |
| Record access | "Who may read each record is checked." (verified apps) | E |
| Public parts | "These parts are public: …, because …. Only the exact spelling of each path is public." | E |
| Openings for a role | "/admin/team is open to everyone with the app's user role inside /admin, which needs the admin role. Only the exact spelling is open." | E |
| A port for local publishers | The copy, loopback address, port, direct access to the web service and reason | E |
| Network readers | "Admits readers from these networks, on every route that admits network readers: ward-4." | E |
| Emergency cards | "An emergency card with the role charge-nurse reaches every page that role reaches in this app, its forms included. A scan lands on: /handover." | E |
| Framing | "Cannot be framed by another site in browsers that send fetch metadata", or "May be framed by: …". A third-party product is never framed by another copy through a grant, because it cannot ask `framable`; its own frame headers decide wherever the proxy lets a frame load through (A2.5). For a third-party product: "May be framed wherever the product's own policy allows." for a wholly public product; with public parts, "Its sign-in parts cannot be framed by another site in browsers that send fetch metadata; its public parts may be framed wherever the product's own policy allows."; and otherwise "Cannot be framed by another site in browsers that send fetch metadata." | E; for a third-party product, E when it has no public parts, E/A with public parts, and A when it is wholly public |
| Webhooks | "Accepts deliveries at … checked by a shared header", or "…; the sender is not checked by the platform" | E or A |
| Outbound | "Containers web and poller reach only: …", naming every container that holds the app's outbound access, or "Unrestricted network access, not seen by the platform." | E or S |
| Refused outbound | "N attempts to other names were refused this week at the egress proxy. A name the app could not look up is not counted." (B7) | E, and partial |
| Browser | "Pages may load from: …. A page can still send data elsewhere by navigating or through WebRTC.", or "Sets its own browser policy; not checked." | E, or A |
| Email | "Sends email: purpose …" | E for the relay; S for the purpose |
| Directory | "Reads the members of these groups even when nobody is signed in: volunteers.", naming every granted group, while the sign-in service offers the directory. Where the sign-in service lacks the directory, the report shows the missing-feature line instead. | E |
| Retention | "Says it keeps records for …" | S |
| Storage and backup | Each folder, and how it is backed up: "The files in /uploads are copied each night, with any SQLite database in them copied safely. Each database is copied at its own moment, so databases the app writes together may not agree with each other in a copy.", "The SQLite databases in /data are copied each night, each at its own moment; a night with none to copy is reported as a failure.", "The database in /var/lib/postgresql/data of container db is dumped each night." | E |
| Files of a container with its own image | "The files in /data of container store are copied each night while it runs, with any SQLite database in them copied safely, each at its own moment. The platform cannot tell whether another kind of database is kept there." | A |
| Health | "Docker does not check whether the app is healthy. The deploy waits until the app answers / with a status below 500.", or "Docker does not check whether container db is healthy." | E |
| Memory | "Memory each container may use: web 256 MB, db 512 MB.", naming every container, those at the server's default included. Each ceiling is converted from its declared unit to MiB and printed as MB, so `1g` is printed "1024 MB" and `16384k` "16 MB". A ceiling that is not a whole MiB is rounded up to two decimal places. | E |
| Each protection a container goes without | One line for each, as A5 lists, with each capability's reach: "Container db runs as root inside its own container. Only Docker's isolation separates it from the server.", "Container db can change the owner of files in its own folders, and nothing outside its container." A container with none of these lines has every protection | E |
| Sign-in service limits | "The sign-in service ends an administrator's elevated access … after the last second factor." | S |
| Login | "Has its own sign-in." | S |
| Approval | "Its grants were approved with the administrator's key on 15 December 2026. Updates to its image since then were accepted automatically." | E |
| Cookies | "The app's cookies are kept to its own host. A cookie its own pages' script sets is not. Its cookies are low priority, so Chromium removes them before a sign-in cookie when one site holds too many. Firefox ignores the priority." | E, and partial |

## A12. The questions put to the owner

The platform asks the owner as few questions as it can. Where a secure default answers a question, the platform uses the default and does not ask. The tool writes every value a person need not choose: the image digests, each webhook's secret and each copy's subdomain.

Every grant is still approved under the two-signature rule (A7.1). Most grants repeat an ask that the author has already made and explained, such as a public route, an outbound host, email or a larger body, and `backbar grant` writes those from `backbar.yaml` with the author's reason. The administrator approves them when signing the change, and is not asked a separate question about each (owner, 16 December 2026; settled).

`backbar.yaml` does not name a webhook's `check`, so the administrator chooses it in the webhook's grant: `check: { header: <name> }`, with the header's name, or `check: app`. The file check refuses a webhook grant that names no check.

Five decisions remain, because each one changes what the platform can promise. An assistant helping the owner asks each one in the words below, only when the copy's `backbar.yaml` raises it, explains the answer's consequence by reading out the report line, and writes the grant from the answer. The owner's reason becomes the grant's `why`.

| The question, in plain words | When it is asked | A yes writes | The report line the answer produces |
|---|---|---|---|
| "Should <app> run as a third-party product? It would decide its own access inside the site, and it would not have every protection of an app built for Backbar." | `backbar.yaml` uses a form from A4, such as `[any]` or `login: own` | `grants.third_party: { why }` | "Everyone with the role may reach the whole site; the product decides access within it.", and each line of A4's table that applies. A no refuses the copy. |
| "May container <c> of <app> run without this protection: <the protection, in A5's words>?" | `relax` or `capabilities` is declared on any container | `grants.relax: [{ service, relax, capabilities, why }]` | Each line of A5's tables for the protection, such as "Container db runs as root inside its own container. Only Docker's isolation separates it from the server." A no refuses the copy. |
| "The platform cannot back up <folder> of container <c>. Should <app> run with that data not backed up?" | A `data` folder declares `backup: none`, which includes every folder of a database the platform cannot dump, and the `/data` of a Redis used as a cache that keeps one | `grants.unbacked: [{ service, path, why }]` | "The platform does not back up /data of container redis. Reason: …", at the top of the app's section. A no refuses the copy. |
| "Should readers on <network> reach <app>'s wall pages without signing in?" | A route admits `network` readers | `grants.readers.network: { networks, why }` | "Admits readers from these networks, on every route that admits network readers: ward-4." If the owner grants no network, the file check holds the deploy (A7). Any running copy stays unchanged. The author can remove `network` from every route that asks for it. |
| "What is the most sensitive information people will put into <copy>: none, personal information, or health information?" | Always, once for each copy | `grants.data: { class, why }`. An answer of `none` writes no grant. The answer must equal the class that the app's `backbar.yaml` declares, because every copy holds the same `backbar.yaml` (A1), and the file check refuses a grant of any other class (A7). An owner whose honest answer is higher than the declared class cannot run the copy until the author raises the class. | "Holds personal information.", or for health information in an app that is not verified, "Holds health information without record-level checks. Reason: …", shown first. A server that holds health information also takes the measures of `compliance/scope-determination.md`. |

The assistant does not ask about anything else, and does not offer the owner a choice that the platform has already made safely. A question the owner cannot answer is left unanswered, and the copy waits, unchanged, until the owner can.

---

## A13. Switching an existing server to version 1

These are conditions for the switch. Complete the checks before enabling version 1 on a server. Confirm support for each form in the schema, the renderer and the target server before switching. A declared feature alone gives no evidence that the running sign-in service or proxy enforces it.

### A13.1 Access to the same pages

**Emergency cards.** The administrator reissues any card that holds `user` under a dedicated card role in the same copy (A3). The replacement opens the same pages, forms and assets. Its scan lands on the same card page. Check that the sign-in service enforces `@card-may-hold` before switching. The pinned service skips that line. The administrator checks the old and new access side by side and retires the old cards when the replacements are handed over. A card never holds `user`. <!-- CV-057 CV-086 CV-113 CV-114 CV-147 CV-264 -->

**Network readers.** Before the switch, the administrator reads every live network grant on each server. The administrator records each grant for the same copy and the same pages in the server repository. A route declares its readers. The copy's decisions file lists the granted networks (A7). Compare the resulting access for every network and page with the live access. If a copy-wide list would add a page or lose a page for any network, stop the switch. Check the sign-in service against the manifest, including a network without a grant. After the switch only the server's files grant access to a network. The Apps page can no longer grant a role to a network. <!-- CV-063 CV-072 CV-075 CV-176 CV-270 -->

### A13.2 Sites and addresses

**A static site.** Each static site becomes a Block app with its own image. It uses the same declaration format as any other app (A1). The image carries the site's headers, icons, card page and reader mark. It serves the reader mark from the verified reader kind. Only the public icons and other deliberately public files have public routes. Keep the same gates on the pages behind them and keep private answers out of shared caches. Check saved links, including the card landing page, against the new copy. A Block site or another app may occupy the server's apex, the domain without a subdomain. Only one site may occupy a name. <!-- CV-055 CV-222 CV-224 CV-225 CV-230 CV-257 CV-312 CV-314 CV-315 CV-317 CV-318 CV-410 CV-411 CV-425 -->

**Hosts without an app.** The server can declare a redirect host or a parked host. The proxy serves each without a container. A redirect keeps its destination, status and access rule. A protected redirect checks the role before revealing the destination. A parked host keeps its certificate and answers 404. Check each address over HTTPS. <!-- CV-226 CV-316 CV-423 CV-424 -->

**Printed links.** An address may contain capital letters. Only the exact spelling opens it. Check the printed address and a changed capital separately. Folder patterns still use lower-case letters. <!-- CV-426 -->

### A13.3 Products and the server's own alerts

**Products that read identity headers.** The product and the editor's broker accept identity headers only from the proxy's fixed address (A4). The product fork and the broker switch in the same release. Remove the old shared header secret at the switch. Serve the editor and its save action on the editor's own host. Check sign-in and a save before the switch. <!-- CV-221 CV-234 CV-252 CV-309 CV-430 -->

**Boards.** The server release ships a read-only board list for the product. The product still reads the granted groups through the members endpoint (A10.5). Check that board membership still follows those groups. Each cover image has its own exact address. A wildcard inside a segment stays invalid. <!-- CV-231 CV-428 -->

**Alerts.** The decisions file of one named copy may grant a port for the server's own publishers. The server binds the port only on `127.0.0.1`. The grant covers only that copy's web service. Check a local delivery and verify that no external interface publishes the port. <!-- CV-432 -->

### A13.4 Installed sites and stored data

**Service workers.** Before switching a site, move its worker script and offline pages into a folder. The release must also retire every previously installed root registration in returning browsers. Refusing an update alone leaves an old worker in control. Test the upgrade in a browser that already has the old worker. Check that the root registration disappears, the replacement works offline only inside its folder and the sign-out request reaches the sign-in service. The root ban in A2.5 stays in force. <!-- CV-429 -->

**Pages.** Test each app under the platform's default page policy before the switch. Keep an app's stricter restrictions alongside the platform policy. If any page depends on a permission the policy refuses, fix the page or settle its declared requirement before the switch. <!-- CV-441 -->

**Data.** The deploy moves the contents of each renamed volume once, before the copy first starts. Check the source and destination before starting the copy. A failed move stops startup. A repeated deploy must preserve any later writes in the new volume. People sign in once more after the switch. <!-- CV-439 -->
