# `backbar.yaml`, version 1

This page defines version 1 of `backbar.yaml`, the file that says what an app is and what it asks for, and of `backbar-decisions.yaml`, the file that says what one server allows one copy of that app. The page also says how the proxy and the sign-in service enforce what the two files declare.

This folder holds:

- `README.md`, this definition;
- `backbar.schema.json`, a JSON Schema (draft 2020-12) for `backbar.yaml`;
- `backbar-decisions.schema.json`, a JSON Schema (draft 2020-12) for `backbar-decisions.yaml`;
- `examples/valid/` and `examples/invalid/`, the shared examples that every tool reading these files tests against.

**The schemas and the examples.** A schema checks the rules that one file can show on its own. A rule that compares two keys, two files or a file with the server needs a tool, and a note marked **Tool check** beside the rule says so. An example's file name ends in `.backbar.yaml` or `.backbar-decisions.yaml`, which names its schema. A `backbar.yaml` example and a decisions example with the same name before that ending are a pair for one copy. The folder `examples/valid/two-copies/` holds one `backbar.yaml` and the decisions files of two copies of it. Each invalid example begins with two comment lines: `# breaks:` names the rule it breaks, and `# check:` says whether the schema refuses it (`schema`), a tool must (`tool`), or the duty is the author's alone (`author`). An example marked `tool` or `author` passes its schema, and one marked `author` passes every tool as well. Every `pattern` in the schemas is read as ECMA-262 reads it, which JSON Schema requires: `$` matches only at the end of the string. Python's `re`, and `jsonschema` with it, also lets `$` match before a final newline. An implementation must treat `$` as the end of the string, for example with `\Z` in Python, and the examples whose values end in a newline test this. `scripts/tests/test_backbar_yaml_spec.py` in this repository checks every example against these markings.

`backbar-server.yaml` (A8) is not given a schema here, because A8 lists only the keys this definition uses and not the whole file.

# Part A · The definition

## A1. Two files, two kinds of app

**The two files.**
- `backbar.yaml` says what an app is and what it asks for.
- `backbar-decisions.yaml` says what one server allows one copy of that app.

The server repository holds both in the copy's folder, `apps/<copy>/`. The folder's name is the copy's name. That name is also the app's name at the sign-in service, and the name of its web service.

**Two copies of one app.** Each copy has its own folder. Both folders hold the same `backbar.yaml`, unchanged, and each holds its own `backbar-decisions.yaml`. The `name` in `backbar.yaml` is only the folder name that `backbar app add` suggests for a first copy; the platform never reads it to name a running copy.

**Who writes `backbar.yaml`.**
- For an app built for Backbar, the app's author writes it at the root of the app's repository. The app's CI writes the same file into the image as the label `run.backbar.declaration`.
- For an image built elsewhere, the server's administrator writes it, usually with `backbar declare --image <image>`, which reads the image's port, volumes and health check.

**When the label matters.** At each deploy, the platform compares the image's label with the copy's file.
- An image with the label is refused when the two differ.
- An image with no label is accepted, and the report says that its declaration was written by the server's administrator.

**How a change reaches the server.** A change to either file, or to the server's own settings, is accepted only under the two-signature rule in A7.

**The two kinds of app.**
- **An app built for Backbar** declares each route, and the platform enforces each one. It is *connected* by default. It is *verified* when its image carries a build attestation from Circuit's CI, which also checks who may read each record.
- **A third-party product** is an app the owner has granted third-party treatment in the decisions file (`third_party`). An app never claims this for itself. Without the grant, the coarse forms in A4 are refused.

## A2. `backbar.yaml`

### A2.1 Keys

The keys below are required unless they are marked optional. A key that a tool fills is still required, but nobody needs to be asked for its value. In the Report column, **E** means enforced by the platform, **S** means stated and not checked, and **A** means left to the app.

| Key | Values | Meaning | Enforced by | Report |
|---|---|---|---|---|
| `backbar` | `1` | The schema number. Version 1 accepts only `1`. From version 2 on, a server accepts the current number and the one before. | The file check | |
| `name` | A name (A2.6) | The default copy name, used when a copy's folder is created | The file check | |
| `title` | Text | The name people see | The sign-in pages | |
| `site.subdomain` | A DNS label (A2.6) | The default subdomain. A copy may set another. | Machine refuses a subdomain already in use | |
| `site.port` | 1024 to 65535 | The port the app listens on. `backbar declare` fills it from the image. | Machine | |
| `site.health.command` | A list, `[CMD, <program>, <arguments>…]` or `[CMD-SHELL, <one command line>]` | The check Docker runs inside the container. An exit status of 0 means healthy. For an image built elsewhere, `backbar declare` writes it, requesting `site.health.path` with a client the image already has, and refuses, with a message, when the image has none. For an app built for Backbar, the author writes it; Circuit's starter writes one. Machine never guesses a command at render time. | Docker, and the deploy, which waits for the container to be healthy | |
| `site.health.path` | Optional; a path, default `/` | The path `backbar declare` uses when it writes `site.health.command`. The platform reads it for nothing else. | `backbar declare` | |
| `run.entrypoint`, `run.command`, `run.environment` | Optional. The first two are lists of strings; `run.environment` maps setting names to text. | How to start an image built elsewhere. `run.environment` may not set a name the platform supplies. A value may name one of the copy's declared settings, or `BACKBAR_PROXY_ADDRESS`, as `${NAME}`, as a service's `environment` may (A5, A6). | Compose, rendered by Machine | |
| `data.class` | `none`, `personal`, `health` | The most sensitive information the app holds | Compared with the grant | E |
| `data.retention` | Optional; whole days, such as `365d` (A2.6) | How long the app keeps a person's records | Nothing | S |
| `storage[]` | Optional | Every folder the app writes, as a path inside the container (A2.2) | A read-only root, with volumes at these folders only | E |
| `roles[]` | Optional | Roles beyond `user`, each with `name` and `label`, and optionally `card: true` | The sign-in service's roles | E |
| `site` and `routes[]` | Required. Version 1 has no app without a site. | A3, or A4 for a third-party product | The proxy | E |
| `browser` | Optional; an object with the three keys below, or, for a third-party product only, the text `own` (A4) | The browser policy the proxy sends | The proxy | E, or A for `own` |
| `browser.hosts[]` | Optional | Outside hosts a page loads from or sends to, each with `use`. A copy on the same server is never named here (A2.5). | The proxy's content security policy | E |
| `browser.inline_scripts`, `browser.inline_styles` | Optional; `true` or `false`, default `false` | Whether pages use inline script or style | The proxy's policy | E |
| `browser.framable` | Optional; `true` or `false`, default `false` | Whether another copy on the server may frame the app. The grant names which copies. | The proxy's policy | E |
| `outbound` | Optional; a list of hosts, each with `host` and, optionally, `purpose`; or, for a third-party product only, the text `any` (A4) | Outside hosts the server side calls. The mail relay is not listed here, because `email` opens it. | The egress proxy | E; the purpose text is S; `any` is S |
| `email` | Optional; `{ purpose }`, where `purpose` is required | Whether the app sends mail | The relay settings are supplied only with a grant | E; the purpose text is S |
| `directory[]` | Optional extension; each entry `{ group }` | Groups whose members the app reads when nobody is signed in | The sign-in service, if it offers the extension | E |
| `settings[]` | Optional | Every setting the app reads, each with `name`, `secret` (`true` or `false`), `required` (`true` or `false`), and optionally `purpose` and `default`. `default` is text, allowed only with `secret: false`, and is the value when the administrator sets none, such as `redis:6379` for the app's own service. | `set-app-secret.sh` and the deploy | E; the purpose text is S |
| `services[]` | Optional | Extra containers (A5) | Machine | E |
| `resources.memory` | Optional; a memory size (A2.6), default from the server, 256m | The web service's memory ceiling. Above the default needs a grant. | Docker | E |
| `login` | Optional, for a third-party product only; `own` | The product has its own sign-in as well (A4) | Nothing | S |
| `websocket`, `max_body` | Optional, at the top level, for a third-party product only | One value for the whole site (A4) | The proxy | E |
| `deploy.migration` | Optional; `none`, `compatible` or `incompatible`, default `incompatible` | Whether the previous release still reads this release's data | The deploy's decision to roll back | S |
| `circuit` | Optional; an object | Records and libraries, for a verified app. Circuit's own published schema defines the contents. The platform reads them only when the image carries Circuit's attestation, and otherwise ignores them. | Circuit | E, when verified |

> **Tool check.** Whether a subdomain is already in use is a check against the server. Whether each `${NAME}` in `run.environment` names a declared setting or `BACKBAR_PROXY_ADDRESS` needs a tool.

**`$` in the file.** Every `$` in `backbar.yaml` is literal, apart from an exact `${NAME}` in `run.environment` or a service's `environment` that names one of the copy's declared settings or `BACKBAR_PROXY_ADDRESS`. Machine substitutes each `${NAME}` itself, from the copy's own settings or, for `BACKBAR_PROXY_ADDRESS`, the copy's proxy address, and writes every other `$` into the compose file as `$$`, so Compose resolves nothing from the deploy's environment. A shell's `$PORT` in a `CMD-SHELL` health command therefore reaches the shell unchanged. Machine writes every `$` in a substituted value as `$$` too, so a value is never read again: an administrator's `k9$Qx27` arrives intact, and a default of `${CMS_AUTH_GATEWAY_SECRET}` arrives as that literal text.

### A2.2 Storage

Each entry names a folder inside the container, never a file. The platform never guesses from a name, so `/data/app.db` is a folder called `app.db`. Each `data` and `cache` folder is a volume created empty: the image's own files at that path are not copied into it.

- **`kind`** is one of:
  - `data`, a volume that is backed up;
  - `cache`, a volume that is not backed up;
  - `temp`, memory, which is emptied at each start and may set `size`, a size (A2.6).
- **`backup`** is required for `data` and refused for `cache` and `temp`. It names the method that backs the folder up, and support for a new engine is added as one more method. It is one of:
  - `files`, the folder's files, for plain files such as uploads;
  - `sqlite`, a consistent copy of each SQLite database in the folder;
  - `postgres`, a dump of the database that the service's `POSTGRES_DB` names, for a `services` entry that runs PostgreSQL. Each PostgreSQL service is dumped on its own, and has at most one such folder;
  - `mariadb`, a dump of the database that the service's `MARIADB_DATABASE` names, taken while the service runs, for a `services` entry whose image is MariaDB;
  - `stopped`, the folder's files, copied each night while the service is stopped, for a database the platform has no method for, such as MongoDB or Redis (A5);
  - `none`, no backup, only with the owner's `unbacked` grant (A5, A7).

A service may declare `temp` folders as well as `data` and `cache` (A5). A copy of a running database's files may not restore, so a database the platform has no method for uses `stopped`, and the report says how long the service is stopped each night. `files` and `sqlite` are accepted only on the app's own folders. A service with its own image may keep data with any image, using `postgres`, `mariadb`, `stopped` or `none`.

> **Tool check.** A tool checks that a service with `backup: postgres` runs PostgreSQL and has at most one such folder, and that a service with `backup: mariadb` runs MariaDB. The invalid examples `postgres-backup-without-postgresql` and `postgres-two-folders` show them, and the valid examples `two-postgres` and `other-database` show two PostgreSQL services dumped apart and another database kept with `stopped`. The schema refuses `postgres`, `mariadb` and `stopped` in the app's own `storage`, and `files` and `sqlite` on a service's.

### A2.3 All the enumerations

| Key | Values |
|---|---|
| `data.class` | `none`, `personal`, `health` |
| `storage[].kind` | `data`, `cache`, `temp` |
| `storage[].backup` | `files`, `sqlite`, `postgres`, `mariadb`, `stopped`, `none` |
| `services[].relax` | `root`, `writable_root`, `capabilities`, `no_health` |
| `services[].relax[].capabilities` | `CHOWN`, `DAC_OVERRIDE`, `FOWNER`, `FSETID`, `KILL`, `SETUID`, `SETGID` |
| `routes[].who` | a role name, `user`, `public`, `webhook`, `platform` |
| `routes[].readers` | `person`, `network`, `card` |
| `routes[].methods` | A list of `GET`, `POST`, `PUT`, `PATCH`, `DELETE` and `OPTIONS`; or, for a third-party product only, the list `[any]`, which holds nothing else |
| `browser`, `outbound`, `login` in their text forms | `own`, `any`, `own`, for a third-party product only |
| `browser.hosts[].use` | `script`, `style`, `image`, `font`, `media`, `connect`, `frame`, `form` |
| `deploy.migration` | `none`, `compatible`, `incompatible` |
| The decisions file's `deploy.strategy` | `recreate`, `blue-green` |
| The decisions file's `deploy.tier` | `noswap`, `batch` |
| A webhook grant's `check` | `{ header: <name> }`, `app` |

`user`, `public`, `webhook` and `platform` may not be used as role names.

> **Tool check.** A `who` that names a role must name a role the app declares under `roles`. The text forms and `[any]` are for a third-party product only, and the `third_party` grant that allows them is in the decisions file, as `third-party-text-forms` shows.

### A2.4 A complete example

This is the file for the app whose decisions file is shown in A7. The same file is `examples/valid/complete.backbar.yaml`.

```yaml
backbar: 1
name: requests
title: Equipment requests
site:
  subdomain: requests
  port: 8080
  health: { command: [CMD, /app/requests, healthcheck] }
data: { class: personal, retention: 730d }
storage:
  - { path: /data, kind: data, backup: sqlite }
  - { path: /uploads, kind: data, backup: files }
  - { path: /tmp, kind: temp, size: 64m }
roles:
  - { name: admin, label: Approver }
routes:
  - { path: /, methods: [GET], who: public }
  - { path: /requests/**, methods: [GET, POST], who: user }
  - { path: /admin/requests/*/approve, methods: [POST], who: admin }
  - { path: /attachments/**, methods: [GET, POST], who: user, max_body: 20m }
  - { path: /exports/*.csv, methods: [GET], who: admin, download: true }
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

With no `browser` key, the proxy sends this content security policy on every response of an app built for Backbar, in place of any policy the app sends. The proxy deletes the app's own `Content-Security-Policy`, `Content-Security-Policy-Report-Only`, `Report-To`, `Reporting-Endpoints` and `NEL` headers, so that a page cannot name a report address on another host. A third-party product receives no policy from the proxy, and keeps its own (A4). The proxy does not keep a nonce or hash from the app's own policy, so an app built for Backbar serves its scripts as files. A script that every framed page loads, such as Circuit's `/kit-frame.js`, is declared as a public `GET` route, because it holds no data and a framed page may be public or shown to a network reader. Like every public route, the frame script needs the owner's grant (A7). `circuit routes` writes the route, and `backbar grant` proposes the grant `public: [{ path: /kit-frame.js, methods: [GET], why: "the script that a framed page loads" }]`, which the administrator accepts with the copy's framing grant. The report lists it on the framing line as "the frame script, public", not as a separate public part.

`default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; connect-src 'self'; object-src 'none'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'`

- A page's own `fetch()` and WebSocket calls to its own address are allowed, by `connect-src 'self'`.
- A page's own form posts are allowed, by `form-action 'self'`.
- A page may not load from any other host, fetch from one, run inline script or style, or be framed.
- A page can still send data to another host by navigating, or through WebRTC, which neither Chromium nor WebKit holds to `connect-src`. No header closes WebRTC.

**Service workers.** An app may run a service worker whose script sits in a folder, such as `/static/sw.js`, and the worker's scope is then at most that folder. The proxy refuses with 403 a worker script in the root folder, which browsers fetch with the header `Service-Worker`, and deletes `Service-Worker-Allowed` from every answer, so no worker can take the scope `/`. Every navigation to `/_backbar/`, including the sign-out form, therefore reaches the sign-in service. A worker that a browser registered before this rule stays until it is unregistered.
- Each `browser` ask adds only what it names. A host is added to the directive for each of its uses, and a use whose directive is absent above, `media` or `frame`, adds that directive as `'self'` and the host. `inline_scripts` and `inline_styles` add `'unsafe-inline'` to `script-src` and `style-src`. A granted `framable` sets `frame-ancestors` to `'self'` and the granted copies' addresses.

**Framing between copies.** Nobody writes a copy's address. The copy that is framed asks `browser.framable`, and its grant names the copies that may frame it. The proxy then adds the framed copy's address to `frame-src` in each named copy's policy, so the framing copy declares nothing. Inside a frame, a person sees the framed copy's pages only when already signed in there, because the sign-in host cannot be framed. A person who holds no role in the framed copy sees its refusal inside the frame.

### A2.6 Names, hosts, sizes and durations

These forms are Machine's existing checks.

| Form | Rule | Used by |
|---|---|---|
| A name | `^[a-z][a-z0-9-]{0,62}$`, with no `--`, and not `auth`, `caddy`, `ci-smoke`, or a name beginning `auth-`, `caddy-` or `egress-`. Machine names a copy's services `<copy>--<service>`, so two copies' service names never meet. | `name`, and the copy's folder |
| A role | `^[a-z][a-z0-9_-]{0,31}$`, and not `user`, `public`, `webhook` or `platform` | `roles[].name` |
| A service | `^[a-z][a-z0-9-]{0,31}$`, and not `app` | `services[].name`, which is also its host name |
| A setting | `^[A-Z][A-Z0-9_]{0,127}$`, and not a name the platform supplies (A6) | `settings[].name`, environment keys |
| A network or group | `^[a-z0-9][a-z0-9_-]{0,63}$`. The sign-in service's administrator names each network and its addresses in the sign-in service. `backbar.yaml` never names a network; the owner names one in the decisions file. | network grants, `directory[].group` |
| A DNS label | `^[a-z0-9]([a-z0-9-]*[a-z0-9])?$`, at most 63 characters | `site.subdomain`, a copy's `subdomain` |
| A host | A lower-case DNS name with at least one dot, with no wildcard and no port. An `outbound` host may add `:587` or `:465` for mail. | `outbound[].host`, `browser.hosts[].host` |
| A header name | `^[A-Za-z][A-Za-z0-9-]{0,63}$`, and not one beginning `Remote-`, `X-Auth-` or `X-Forwarded-`, nor `Cookie`, `Authorization`, `Host`, `Connection`, `Upgrade`, `Origin`, `Trailer` or one beginning `Sec-`, nor any name or family that A9 strips | a webhook grant's `check.header` |
| A text | One line of 1 to 200 characters, with no control character (U+0000 to U+001F and U+007F to U+009F, which include the tab and line breaks), no U+2028 or U+2029, no bidirectional control (U+202A to U+202E, U+2066 to U+2069), and no lone surrogate (U+D800 to U+DFFF). A label or `card_page` has at most 64 characters. Machine refuses the file before it renders anything, so no text can add a line or a field to the roles manifest (A10.5). | `title`, `roles[].label`, `card_page`, every `purpose` and every `why` |
| A body size | `^[1-9][0-9]{0,5}[kmg]$`, decimal | `max_body` |
| A memory size | `^[1-9][0-9]{0,5}[kmg]$`, binary, and at least `16m` for a ceiling | `resources.memory`, `services[].memory`, `temp` `size` |
| Whole days | `^[1-9][0-9]{0,4}d$` | `data.retention` |

A body size is decimal: `k` is 1,000 bytes, `m` is 1,000,000 and `g` is 1,000,000,000, as Caddy counts `KB`, `MB` and `GB`, and Machine writes `1m` as `1MB`. A memory size is binary: `k` is 1,024 bytes, `m` is 1,048,576 and `g` is 1,073,741,824, as Docker reads them, and Machine passes the value to Docker unchanged.

> **Tool check.** The minimum of `16m` for a memory ceiling needs a tool, because the schema's memory size also serves a `temp` folder's `size`. The examples `memory-below-16m` and `service-memory-below-16m` show it. The schema refuses `--` in a name.

## A3. Routes

**Patterns.** Each route has a pattern of one of three shapes.
- An **address** is a path of literal segments, such as `/admin/report` or `/robots.txt`, or `/` itself.
- A **folder** is literal segments followed by `/**`, such as `/admin/**`. A folder for a role or a webhook covers its own address and everything beneath it. A public folder covers only the paths beneath it, so `/admin/pub/**` makes `/admin/pub/x` public and leaves `/admin/pub` to the route around it. `/**` is the whole site.
- A **wildcard route** contains a segment `*`, which stands for exactly one segment, or ends in a segment `*.ext`, which stands for one segment ending in that suffix, such as `/calendar/*.ics`.
- A literal segment is written in lower case, from letters, digits and `- . _ ~`. `**` appears only as the final segment of a folder, and no other segment may hold a `*`, so `page*` is refused.
- A pattern has at most 16 segments.
- Nothing at `/_backbar` or under `/_backbar/` may be declared. On every address, the proxy sends that prefix to the sign-in service before it tries any declared route, so `/**` never covers it. The proxy recognises the prefix in any ASCII case, so `/_BACKBAR/x` reaches the sign-in service too. On an app built for Backbar, a path with `%` is refused with 400 before this step. On a third-party product, whose path rule is wider, the proxy also recognises the prefix after decoding, so `/%5Fbackbar/x` reaches the sign-in service.

**The stem.** The stem of a name is the text before its first dot, after any leading dots: the stem of `report.json` is `report`, and `.well-known` is its own stem. Rails, Express and several other frameworks send a name and the same name with any format suffix to one action, so the rules below treat a name and its suffixed forms as one.

**The three rules.** Machine's file check applies three rules, and each is a comparison of patterns segment by segment. The check tries no requests and has no limit on the work it does, so it gives the same answer for every file of the same size. Where a rule asks whether two routes have the same `check`, a webhook's header check counts together with its path, because each grant holds a secret of its own, and `check: app` counts alone. Whether one route admits no more than another compares the checks as written, so an address inside a webhook folder with the same check is an opening, as `webhook-checks` shows. `webhook-header-stems` shows two header checks refused by rule 2.
1. **A role changes only at a folder or an address.** Two routes whose patterns can name the same path must have the same `who`, `readers` and `check`, with two exceptions. Two folders may differ, because one then lies inside the other. An address may differ from the route around it if the address admits no more than that route, or if that route contains the address as written, which makes the address an opening (below). Two patterns can name the same path when, segment by segment, a literal meets an equal literal, `*` meets any segment, `*.ext` meets any segment with that suffix, and `/**` meets any rest; their final segments are compared by stem. So `/requests/*/approve` for `admin` is refused inside `/requests/**` for `user`, and `/calendar/*.ics` is refused as public inside `/calendar/**` for `user`.
2. **Names that differ only in a suffix share one rule.** Addresses and folders in the same folder whose names have the same stem have the same `who`, `readers` and `check`, so `/report` and `/report.json` go together, and so do `/admin/**` and `/admin.json`.
3. **A `POST` is no more open than the route around it.** A route that allows `POST` admits no more than any other route on the same pattern, or on a folder that contains it, which allows any method besides `POST`. Rails, Laravel, Symfony and Express let a `POST` body name any other method, `GET` included.

No method may be allowed by two routes on one pattern, `GET` includes `HEAD`, and `[any]` includes every method.

> **Tool check.** The three rules compare routes with each other, so Machine's file check applies them, with the rule of one method per pattern. The invalid examples `wildcard-boundary`, `ext-opening`, `wildcard-over-wildcard`, `suffix-stem-public`, `suffix-order-role`, `suffix-cover-glob`, `headcap`, `casehook`, `mixcase` and `thirdparty-h2a` show rule 1; `suffix-siblings`, `report-pair-differs`, `suffix-cover-exact`, `suffix-cover-doublestar`, `override-through-stem` and `override-through-suffix` show rule 2; `post-through-opening`, `method-override-who`, `method-override-readers`, `method-override-across`, `override-to-get`, `webhook-override`, `pair-webhook-check-app-override` and `third-party-webhook-post` show rule 3; and `method-twice` shows one method per pattern. The valid examples `route-patterns`, `dot-stem` and `optional-segment-declared` show addresses and openings that the rules allow. The schema refuses `partial-wildcard` and `too-many-segments`.

**Which route answers a request.** The proxy first finds the request's owner, then the route.
- The owner is the address the request names, if a route declares that address; otherwise the deepest folder the request falls under; otherwise a wildcard route that lies in no folder. A request with no owner reaches no app.
- An address for a role or a webhook names itself in any ASCII case, its stem with any format suffix, and either with one final slash, so `/report` owns `/REPORT`, `/report.json` and `/report/`. A folder for a role or a webhook names its own address in the same way, and everything beneath it in any case, so `/admin/**` owns `/Admin`, `/admin.json` and `/admin/x`. Only ASCII letters fold.
- A public address or folder names only its exact spelling, and a public folder covers only paths of letters, digits and `- . _ ~` beneath it. Any other spelling, such as `/Static/x` or `/calendar/feeds/roster.ICS`, falls to the owner around it, which is stricter, or to no owner at all.
- Within the owner, a request goes to the route that allows its method. In a folder, a wildcard route inside it that matches the path is tried first. A wrong method is answered 405, to anyone, and never falls through to another owner.

Because a role changes only at an address or a folder, the role a request meets is its owner's role, whichever of the app's own routes the framework then runs. The framework's own order, its case rules and its format suffixes therefore cannot give a request to a different role.

**Openings.** A public or webhook address or folder inside a stricter folder is an opening, such as a public `/admin/help` inside `/admin/**`, or a public `/static/**` inside a `user` `/**`. The author vouches that the app answers an opening from an open action. If the app's framework sends an opening's path to a protected action, for example because `get 'admin/:page'` is declared before `get 'admin/help'`, the proxy cannot see it. A whole folder may be an opening, because the proxy matches a folder as exactly as an address.

**Aliases the app adds.** A route covers only the paths it names. If the app's framework adds optional segments, such as a locale scope in Rails or `/:lang?/…` in Express, the author declares each prefixed form as well, for example `/fr/summary` beside `/summary`, or a folder `/fr/**` with the same rule as the site. The proxy cannot see a framework's optional segments.

> **Left to the app.** Declaring each prefixed form is the author's duty, because no tool can read the app's router. The invalid example `optional-segment`, marked `author`, shows a missing alias, and the valid example `optional-segment-declared` declares it.

**What a request path may contain.**
- The path of a request to an app built for Backbar may contain only letters, digits and `- . _ ~`, in segments separated by single slashes. A path that also contains a `%`, a space, brackets, `@`, `;` or a `.` or `..` segment is refused with 400.
- The query string is not examined, so an email address or a file name belongs in the query or the body, and an identifier belongs in the path.
- Capital letters are allowed, and the proxy forwards the path exactly as it was sent.
- A query string with a key that a parser decodes or normalises to `_method` is refused with 400. That covers any case, a percent-encoded letter such as `%5Fmethod`, the PHP spellings `.method`, `[method`, `+_method` and `_method%00`, and the bracketed forms `[_method]` and `%5B_method%5D` that Express's query parser unwraps. A key such as `payment_method` is not affected. This refusal is a second line of defence behind rule 3, which covers a method named in the body too.
- A request target in absolute form that names another host is refused with 421. The target `*` is answered by the proxy itself: `OPTIONS *` receives 200 with no body, and any other method receives 400. Neither reaches the app.
- A third-party product has the wider path rule in A4.

**`who`.**
- **A role name.** The person must hold that role.
- **`user`.** The person must hold any role in the app.
- **`public`.** Anyone may reach the route, by the owner's grant.
- **`webhook`.** Another server may reach the route, by the owner's grant, which names how the sender is checked.
- **`platform`.** This is reserved. The proxy refuses every request to such a route with 403.

**`readers`.** This is optional, and the default is `[person]`. A list that is given must include `person`, and the file check refuses one that does not. `network` and `card` add kinds of reader to the people the route already admits.

> **Tool check.** The schema refuses a `readers` list without `person`, as `readers-without-person` shows, and Machine's file check refuses it too.

- `network` admits a reader on a network the sign-in service lists, such as a ward's wall display. A network reader holds no role, and arrives with `Remote-User`, `Remote-Email` and `Remote-Roles` empty. A route that admits network readers must have `who: user`, and it admits a person who holds any role, or a network reader from a network that the owner has granted for this copy. The grant is for the copy, so every route of the copy that admits network readers admits the same networks. Every other route admits people only.
- `card` admits a break-glass card. It is used with a card role or with `who: user`, and an exact `GET` route a card may open carries `card_page`, a label. A card arrives with `Remote-User` set to `card:` and the card's number, `Remote-Email` empty, and `Remote-Roles` set to the card's role. The card's own label stays at the sign-in service and is not sent. A card page matches only its declared path in its declared case.

> **Tool check.** Whether `who` names a role with `card: true` needs a tool.
- Both are optional extensions, as is the directory. On a server whose sign-in service lacks one, the app still runs, and a route that needed the extension admits people only: a network reader or a card holder is shown the sign-in page. An app that asks for the directory runs without `DIRECTORY_URL`. The report says plainly that the app is running without a feature it depends on.

**A route's keys.**

| Key | Values | Required | Meaning |
|---|---|---|---|
| `path` | A pattern, as above | Required | The paths the route covers |
| `methods` | From A2.3 | Required | The methods it allows. `GET` includes `HEAD`. A third-party product writes `[any]`, a list that holds nothing else. |
| `who` | A role name, `user`, `public`, `webhook` or `platform` | Required | Who may reach it |
| `readers` | `person`, `network`, `card`; default `[person]` | Optional | Which kinds of reader it admits |
| `card_page` | A label | Optional | Only on an address, whose methods are exactly `[GET]`, and which admits cards: the page's name on the card |
| `max_body` | A size; default `1m`, or `256k` for a webhook | Optional | The largest request body. Above `10m` needs a grant. A body whose declared length is larger is refused with 413 before the route's gate. |
| `download` | `true` or `false`; default `false` | Optional | Sends each response as an attachment |
| `websocket` | `true` or `false`; default `false` | Optional | Allows a WebSocket upgrade on the route, from the app's own address only. No other upgrade is allowed anywhere, and a request with more than one `Upgrade` line is refused. The proxy deletes `Set-Cookie` from the app's 101 answer. |

> **Tool check.** Whether a `max_body` above `10m` has its grant is a check across the two files.

**The health check.** Docker runs the container's health check inside the container, against `127.0.0.1` on `site.port`. It reaches the app directly, never through the proxy or the sign-in service, so the path it requests need not be a declared route. The deploy waits until Docker reports the container healthy. From outside, the health path is treated like any other path. If a route declares it, that route's rule applies. If no route does, a holder of `user` receives 404, and anyone else is sent to sign in. After the deploy, the platform also requests each site's `/` through the proxy, and counts any answer except 502, 503 and 504 as a pass, so a redirect to sign in passes. This second check confirms only that the proxy routes and gates the site, not that the app is healthy.

**Webhooks.** The grant for a webhook route names how the sender is checked.
- With `check: { header: <name> }`, `backbar grant` makes a random secret, stores it encrypted with the copy's other secrets, and prints it once for the administrator to give the sender. The proxy refuses with 403 a delivery that lacks it or carries the header twice, and deletes the header before the app. The app never receives the secret and needs no code for the check.
- With `check: app`, the proxy passes every delivery to the route, and the app must check the sender itself, for example by the signature the sender's service documents. The app's own key for that check is an ordinary setting with `secret: true`. The report says that the sender is not checked by the platform.
- A webhook route is exempt from the cross-site refusal, because a sender is a server. The exemption covers only that route's own methods and exact spelling, never another route on the same pattern.

**What the app receives.**
- `Remote-User` is the key the app stores with a record. For a person it is an opaque key without a colon, which the sign-in service issues when it creates the account and never gives to another account, so an address reissued to someone else arrives with a new key (A10.2). The app does not parse the key or show it, and shows `Remote-Email` instead. A value that contains a colon is never a person, and a network reader arrives with an empty value.
- `Remote-Email` is the address the app shows and sends mail to.
- `Remote-Roles` lists every role the person holds in this app.
- `Remote-Reader` is one of `person`, `network` or `card`, and arrives on every admitted request.
- The app receives these four headers only from the sign-in service. The proxy deletes a client's copy, and a client cannot have them removed after the gate.
- An app built for Backbar accepts `Remote-User`, `Remote-Email`, `Remote-Roles` and `Remote-Reader` only on a connection whose source address is `BACKBAR_PROXY_ADDRESS`, and treats any other request as a stranger's. The app compares the connection's own address, never a forwarded header. The comparison is made on the address, and an IPv4-mapped IPv6 address, such as `::ffff:10.231.1.2`, is compared as its IPv4 address. Proxy networks are IPv4 only, and Machine never enables IPv6 on them. Node and a Python server listening on `::` report the proxy as an IPv4-mapped address, so a literal comparison would treat every signed-in person as a stranger.
- An app built for Backbar reads no forwarding header except the `X-Forwarded-For`, `X-Forwarded-Proto` and `X-Forwarded-Host` that the proxy writes. The proxy refuses a `Host` with any port but 443, so `Host` and `X-Forwarded-Host` name only the copy's own address. The proxy's strip list cannot name every header a framework might trust, so Circuit's server ignores the rest.
- The app reads identity from request headers only. The proxy cannot remove the trailers a client sends after an HTTP/1.1 chunked body, because Caddy's server separates them from the headers before any handler runs, so an app must never read identity from a trailer.

## A4. A third-party product

With the owner's `third_party` grant, `backbar.yaml` may use these coarse forms. A2.1 lists their keys. The report states each form in plain words.

| Form | Meaning | Report line |
|---|---|---|
| One route `{ path: /**, methods: [any], who: user }`, or a role name in place of `user` | One sign-in rule for the whole site. The product decides its own access within the site. | "Everyone with the role may reach the whole site; the product decides access within it." (E for the sign-in; A within) |
| Further routes with `who: public`, such as `/status/**` | Public parts, by grant | "These parts are public: …" (E) |
| `{ path: /**, methods: [any], who: public }` | A wholly public product, by grant | "The whole site is public." (E) |
| `login: own` | The product has its own sign-in as well. The `third_party` grant covers it. | "Has its own sign-in." (S) |
| `browser: own` | The product sets its own browser policy and cross-origin rules. The proxy adds none to any third-party product, whether or not it says `browser: own`. The `third_party` grant covers it. | "Sets its own browser policy; not checked." (A), for every third-party product |
| `outbound: any` | Unrestricted network access, granted as `outbound: { any: true, why }` | "Unrestricted network access, not seen by the platform." (S) |
| `outbound` hosts | As for any app | "Reaches only: …" (E) |
| `websocket: true` and `max_body` at the top level | One value for the whole site. A WebSocket upgrade is allowed on every part that is not public, and never on a public part. | E |

**No split by method.** A product's whole-site rule is one route on `/**` with `[any]`. It cannot be split by method, because a product's own sign-in form and pages post across the site, and its WebSocket carries changes that no method names. A rule such as "only editors change pages" is the product's own setting, and the report marks it A.

> **Tool check.** A tool refuses a coarse form without the `third_party` grant, and a third-party `/**` split by method, as `pair-any-without-third-party` and `third-party-split` show.

**Routes.** A third-party product's routes follow A3's three rules, so a public part inside the whole-site rule is an address or a folder, such as `/status/**`.

**What still applies to a third-party product.** Everything the platform can apply from outside the container: the storage, memory and port rules, the service-worker rule of A2.5, the cookie rename, the cross-site refusal, the refusal of another site's embedded requests and frames in browsers that send fetch metadata, the strip of identity and override headers, the upgrade rule, and the sign-in in front of every part that is not public. A public part is matched as A3 says for public routes: exact case and plain characters only, before any decoding.

**The path rule for a third-party product is wider.** A path may also contain `! $ & ' ( ) * + , = : @`, and a `%` escape whose decoded byte is printable, a space included, and is not one of `% . / ; ? # \`, or is well-formed UTF-8. A dot segment is still refused. Two kinds of escape are refused as well, because a product that routes on the decoded path would read them as plain letters: an escape of an unreserved character (`%2D`, `%30` to `%39`, `%41` to `%5A`, `%5F`, `%61` to `%7A` and `%7E`), and the escaped code points whose case mapping or folding is an ASCII letter (U+0130, U+0131, U+017F, U+212A and U+FB00 to U+FB06). RFC 3986 tells clients to send unreserved characters plain, so no conforming client is refused. A product that normalises paths with NFKC would need the full-width letters refused too. The product's own file names, email addresses and encoded titles therefore reach it, and a public part still cannot be escaped with `..;`, `%2e%2e`, full-width dots or a Unicode look-alike of its name.

**How the product trusts the sign-in.** A product that can read a trusted header, such as Grafana or Gitea, is configured in `run.environment` to read `Remote-User` and `Remote-Email`, and its own login is then redundant. `backbar declare` refuses a product left on another trusted-header name, such as `X-WEBAUTH-USER`, and the proxy strips the common ones from every request in any case. A product that cannot read one keeps its own login behind the gate, and declares `login: own`.

A product that reads a trusted header names `BACKBAR_PROXY_ADDRESS` in its trusted-source setting, such as `GF_AUTH_PROXY_WHITELIST: "${BACKBAR_PROXY_ADDRESS}"` for Grafana. When a product reads a trusted header, has a service, and its environment does not name `BACKBAR_PROXY_ADDRESS`, the report says, at the top of the app's section: "Every container of this copy can sign in to the product as any person." (A). The owner's `third_party` grant covers it.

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

**Which images.** An app built for Backbar keeps its data in SQLite, which is the golden path. A second container may run any image, and the platform does not refuse one for what it runs. It applies every protection it can, and the report names, for each container, each protection it does not apply. A third-party product that needs PostgreSQL brings it as a service, as above.

**What a service gets.**
- It joins the copy's private network, which the web service and every service of the copy share, and nothing else. A poller therefore reaches the copy's Redis by name.
- It has no route from the proxy, no published port and no outbound access unless the app's `outbound` grants it.
- By default it runs as its own user, with a read-only root, no Linux capabilities and `no-new-privileges`, under its memory ceiling, like the app. The platform creates each of its volumes owned by that user.

**Protections a service may go without.** An image that cannot run under one of these protections declares it in `relax`, and the decisions file grants it with a reason. The grant follows A7's rule, so the administrator's key approves it once.

| `relax` | What the platform then does not apply | Report line |
|---|---|---|
| `root` | The service runs as root inside its container | "Container db runs as root inside its own container. Only Docker's isolation separates it from the server." |
| `writable_root` | The service may write outside its declared folders | "Container db can write anywhere in its own file system, which the platform does not back up." |
| `{ capabilities: [<name>, …] }` | The named Linux capabilities are kept, from the seven below. It needs `root`, because a capability does nothing for a container that runs as its own user. | One line for each capability, below |
| `no_health` | Docker does not check the service's health | "Docker does not check whether container db is healthy." |

**Capabilities.** In `relax`, capabilities are written as one entry, such as `relax: [root, { capabilities: [CHOWN, SETUID] }]`, and the grant repeats the same list. `capabilities` may name only these seven, each of which acts inside the container. The file check refuses every other name, including `DAC_READ_SEARCH`, `NET_RAW`, `NET_ADMIN`, `NET_BIND_SERVICE`, `AUDIT_WRITE`, `SETPCAP`, `MKNOD`, `SETFCAP` and every `SYS_*`, and refuses `capabilities` without `root`. `NET_BIND_SERVICE` gives nothing, because Docker already lets a container listen on any port inside its own network. `NET_RAW` would let a container forge packets on the copy's private network.

| Capability | Report line |
|---|---|
| `CHOWN` | "Container db can change the owner of files in its own folders, and nothing outside its container." |
| `DAC_OVERRIDE` | "Container db can read and change any file in its own folders, whoever owns the file, and nothing outside its container." |
| `FOWNER` | "Container db can change the permissions of any file in its own folders, and nothing outside its container." |
| `FSETID` | "Container db can keep special permission marks on files it changes in its own folders; under no-new-privileges the marks grant nothing, and nothing outside its container." |
| `KILL` | "Container db can stop any of its own processes, and nothing outside its container." |
| `SETUID` | "Container db can run its own processes as another user inside its container, and nothing outside its container." |
| `SETGID` | "Container db can run its own processes in another group inside its container, and nothing outside its container." |

Inside its container, root with the seven reaches only its own files. The risk that remains is a fault in Docker or the kernel, because root inside the container is root on the server if such a fault is found, and the `root` line states that reach.

MariaDB 11.4 needed none of them: it ran with a read-only root, no capabilities, `no-new-privileges` and its own user, with two `temp` folders for its socket and its temporary files. MariaDB 11.4's own entrypoint, started as root with only the seven capabilities, set up its data folder, stepped down to its own user and served queries.

**Backups for any engine.** A2.2 gives each `data` folder a `backup`. Each `backup` value names one method, so a dump for another engine is added as one more method.
- **`postgres`.** Each PostgreSQL service with `backup: postgres` is dumped on its own.
- **`mariadb`.** The service must set `MARIADB_DATABASE` and `MARIADB_ROOT_PASSWORD`, the latter from a declared setting. The platform dumps with `mariadb-dump --single-transaction` inside the service's container, reading the password inside the container so that it never appears in a command line on the server. Before the dump, the job asks `information_schema.tables` whether the database holds any table outside InnoDB. If it does, the job dumps with `--lock-all-tables` instead, and the report says: "The app's writes to container db pause while it is dumped each night; last night for 1 second." The dump is one consistent moment for InnoDB tables, and with the lock for every other engine.
- **Rotating the MariaDB password.** The image applies `MARIADB_ROOT_PASSWORD` only when it first creates the database. A change to the setting therefore first runs `ALTER USER` for `root@localhost` and `root@'%'` inside the container with the old password, and only then recreates the service with the new value. If the step fails, the new value is not applied, and a failed dump's report line gives MariaDB's own reason.
- **`files`** is accepted only on the app's own folders. A service with its own image uses a method that knows its engine, `postgres` or `mariadb`, or `stopped`, or `none` by grant, so the platform never copies a running database's files without knowing what the image runs. A service that only holds plain files uses `stopped`.
- **`stopped`** is for an engine without a method, such as MongoDB or Redis, and is accepted only on a folder of a service with its own image. The app's own folders, which `image: app` services share, are never stopped.
  - **The stop.** The job first asks every process in the container except the first to end, with `kill -TERM -1` run inside the container as the service's own user, and then stops the container. A database started by a shell then receives the signal itself. Docker's `init` is not used for such a service, because it hides a kill behind an ordinary exit code.
  - **The limit.** After `kill -TERM -1`, the job waits, within two minutes, until the container has stopped or only its first process is left, which it reads with `docker top`. The night is failed if any process besides the first is still running at the limit, or if the exit code is 137, because the exit code describes only the first process. On a failed night the job keeps the previous night's copy and starts the service again. The report says: "Last night's copy of /var/lib/mongo of container db failed, because the service did not stop within two minutes."
  - **The start, whatever happens.** The job holds a lock, with `flock` on a file under `/run`, for its whole run, and the kernel releases the lock when the job ends, dies or the server reboots. Before the stop, the job writes a marker naming the container, and it removes the marker once the service has started. A restart unit runs at boot and every five minutes, and starts a marked container only when no job holds the lock, so it never starts a service in the middle of a long copy. The job's own exit handler also starts the service.
  - **The window, each night.** The job records how long the service was stopped, and the report shows the latest figure: "The data in /var/lib/mongo of container db is copied each night with the service stopped; last night it was stopped for 3 seconds."

**Data the platform does not back up.** A `data` folder may instead declare `backup: none`, for data the author does not need kept or keeps elsewhere. It needs the owner's grant, `unbacked: [{ service, path, why }]`, and the report says in plain words that the platform does not back the folder up.

**How a service is wired.**
- **Its address.** The app reaches a service by the service's `name`, such as `db:5432`, on their private network.
- **Its settings.** A service's `environment` may name one of the copy's declared settings, or `BACKBAR_PROXY_ADDRESS`, as `${NAME}`, as `POSTGRES_PASSWORD` does above. A service with its own image receives nothing else, so the mail and directory settings do not reach it.
- **Its storage.** A service with its own image mounts only its own `storage`, and never the app's.
- **A service that runs the app's image.** `image: app` names the app's own pinned image. Such a service mounts the app's storage at the same folders, and receives every setting the app receives, mail settings included when email is granted.

**PostgreSQL.** A PostgreSQL service under a read-only root needs the two `temp` folders above for its socket and its temporary files. It must set `POSTGRES_DB` to a plain name, which matches `^[a-z_][a-z0-9_]{0,62}$`, that is not `postgres`, `template0` or `template1`, because a restore into the default database fails while the server holds it. A copy may have several PostgreSQL services, and each is dumped on its own (A2.2).

**Its health check.** A service's `health.command` has the form of `site.health.command`. Machine writes `[CMD, pg_isready, -q, -h, 127.0.0.1]` for an image whose repository is `postgres`. Every other service declares one, or declares `relax: [no_health]` with its grant.

**What a service is not.** A service runs continuously. A nightly job is a service whose own program waits for its time, and the platform has no scheduler.

**Keys.** A service has exactly these keys: `name` and `image`, which are required, and `command`, `storage`, `environment`, `memory`, `health` and `relax`, which are optional. A `memory` above the server's default needs the grant in A7. `command` is a list of strings. A service with `image: app` may not declare `storage` or `relax`, because it shares the app's.

**Pins.** The decisions file pins each service's image by digest, as it pins the app's. A service with `image: app` needs no pin of its own.

> **Tool check.** A tool checks that each `${NAME}` names a declared setting or `BACKBAR_PROXY_ADDRESS`, that each service has its pin, that a service whose image is not `postgres` declares `health` or `relax: [no_health]`, that a PostgreSQL service sets a plain `POSTGRES_DB` other than `postgres`, `template0` and `template1` and has at most one `postgres` folder, that a `mariadb` folder's service sets `MARIADB_DATABASE` to a plain name and `MARIADB_ROOT_PASSWORD` from a declared setting, that a `mariadb` folder belongs to a MariaDB service, that each `relax` and each `backup: none` has one grant, spelt as asked, with capabilities compared as a set, and that a service's memory above the default has its grant. The examples `service-no-health`, `postgres-default-db`, `postgres-two-folders`, `mariadb-without-settings`, `mariadb-database-not-plain`, `pair-relax-without-grant`, `pair-relax-granted-twice`, `pair-relax-stale`, `pair-unbacked-without-grant` and `pair-unbacked-stale` show them. The schema refuses a capability outside the seven, `capabilities` without `root`, `files` or `sqlite` on a folder of a service with its own image, and `stopped` on the app's, as `capability-outside`, `capability-without-root`, `files-on-service`, `sqlite-on-service` and `stopped-on-app` show. The valid examples `mariadb-dump`, `mongodb-stopped`, `other-database` and `two-postgres` show the methods.

## A6. Settings the platform supplies

An app reads these if it needs them. An app may not declare them, and `run.environment` may not set them.

| Name | When | Value |
|---|---|---|
| `PORT` | Always | `site.port` |
| `PUBLIC_URL` | Always | This copy's own address. This is the only way an app learns its address. |
| `TZ` | Always | The server's time zone |
| `SIGN_OUT_URL` | The app has a role route | `PUBLIC_URL` followed by `/_backbar/sign-out` |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `MAIL_FROM` | `email` is granted | The server's relay. The grant opens the relay, so the app does not list it under `outbound`. A service that runs the app's image receives these too; a service with its own image does not. |
| `DIRECTORY_URL`, `DIRECTORY_TOKEN` | `directory` is granted and offered | The directory. When the value is absent, the app runs without it. |
| `BACKBAR_PROXY_ADDRESS` | Always | The proxy's fixed address on the copy's proxy network, an IPv4 address below the network's dynamic range, so Docker never gives it to another container. An app accepts identity headers only from this address (A3). It is the one platform setting a value in `run.environment` or a service's `environment` may name as `${BACKBAR_PROXY_ADDRESS}`, so that a product can name it as its trusted source, as `trusted-header-product` shows. |
| `VPS_EGRESS_PROXY` | `outbound` lists hosts | The egress proxy's address. An app needs no setting to use the proxy: Machine maps each granted host name to the proxy in the container's hosts file, so any client reaches a granted host by its name, over HTTPS on 443 or mail on 587 or 465. Circuit's client reads this setting only to refuse every other private address. |

No setting gives an app its framing ancestors, because the proxy replaces the app's own policy (A2.5). Machine resolves a declared setting, or `BACKBAR_PROXY_ADDRESS`, named as `${NAME}` itself, and no other value in a copy's files is read from the deploy's environment. A substituted value is never read again, so a `$` in it reaches the app unchanged (A2.1).

## A7. `backbar-decisions.yaml`

```yaml
backbar-decisions: 1
image: ghcr.io/backbar-dev/requests:main@sha256:4f1c…
subdomain: requests-north            # optional; the default is backbar.yaml's

grants:
  data:     { class: personal, why: "requesters' names and work addresses" }
  public:   [{ path: /, methods: [GET], why: "the landing page" }]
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
  # a service's relaxations and unbacked folders, when it has them (A5):
  # relax:    [{ service: search, relax: [writable_root], why: "the index writes beside its binary" }]
  # unbacked: [{ service: cache-db, path: /data, why: "rebuilt from the app's own records" }]

deploy: { strategy: recreate, tier: noswap }     # optional; these are the defaults
```

This app declares no services, so its decisions file pins none. An app with services pins each one beside `image`, as `services: { db: postgres:16-alpine@sha256:… }`.

**The grant spellings that this example does not show.**
- Card readers: `readers: { card: { why } }`, beside or in place of `network`.
- Unrestricted network access: `outbound: { any: true, why }`, in place of the list of hosts.
- A third-party product's site-wide `max_body`: one `max_body` entry with `path: /**`.
- Third-party treatment: `third_party: { why }`. It also covers `login: own` and `browser: own`, which need no grant of their own.

**The grant rule.** For every ask in `backbar.yaml` that needs a grant, the decisions file repeats the key under `grants`, as an object with `why`, and as one entry per item for a list. An ask that is `true` in `backbar.yaml`, such as `inline_scripts`, therefore appears here as `{ why: … }`. That is the same key in its granted form, not a second meaning. Each grant is spelt as its ask: `data.class` is granted as `data`, and `browser.framable` as `browser.framable`, which also names the copies that may frame the app.

**What needs a grant.**
- Public routes and webhooks.
- Network readers, for the copy, naming the networks; and card readers.
- Outbound and browser hosts, inline script or style, and framing.
- Email and the directory.
- A data class above `none`.
- A `max_body` above 10 MB, and memory above the server's default for the web service or for any service. A service's memory is granted as `resources: { services: { <name>: <memory size> }, why }`, beside or in place of `memory`.
- Third-party treatment.
- A service's `relax`, and a `data` folder with `backup: none` (A5).

**What needs no grant.** Role routes for people, storage, settings, `services` within the memory default, and `deploy.migration`. The report shows them all.

**Checks on the two files.**
- Each grant names the methods or readers it allows, so that widening a public `GET` to a `POST` needs a new line.
- An ask without a grant holds the deploy, and the message names the missing line.
- A grant with no ask is refused as stale.
- Unknown keys and duplicate keys are refused.

> **Tool check.** These checks compare the decisions file with `backbar.yaml`, so they need a tool. The examples whose names begin `pair-` show them. A YAML parser keeps only the last of two duplicate keys, so the tool that parses a file must refuse a duplicate before the schema sees it. Whether each copy named in `browser.framable` exists on the server is also a check against the server.

**Health information in an app that is not verified.** It needs `data: { class: health, why }` for that copy. The report shows it first, as "Holds health information without record-level checks", with the reason. A verified app needs the same grant, and its report line is an ordinary one.

**Who owns `deploy`.** The `deploy` block in the decisions file belongs to the server's owner. The `deploy` block in `backbar.yaml` holds only `migration`, which belongs to the author.

**What makes an app verified.** An image is verified when all of the following hold for its digest. Otherwise it is treated as connected.
- `gh attestation verify` on the image's digest succeeds with `--signer-workflow backbar-dev/circuit/.github/workflows/app-ci.yml` and `--predicate-type https://backbar.run/attestation/declaration/v1`;
- the signer workflow's ref is `refs/heads/main` or a release tag `refs/tags/v*`;
- the predicate's `label_sha256` equals the SHA-256 of the exact bytes of the image's `run.backbar.declaration` label;
- the label, read as JSON, equals the copy's `backbar.yaml`, read as data.

This is Circuit's format. Verification happens in the server repository's CI, which runs the four checks above on each image digest it sees. Machine holds no GitHub token on a server, so the server does not check an attestation itself. A copy whose digest has passed CI's check is reported as verified. A digest that CI has not seen, such as one arriving by a routine change before CI has run on it, is recorded as connected until CI has checked it. Verification is a note in the report and never decides whether a deploy goes ahead.

**How a person comes to hold a role.** The sign-in service's administrator assigns roles to people or groups for each copy, because each copy is its own app there. Two copies of one image therefore have their own holders. Holding any role in a copy grants `user` in it. `user` may also be assigned on its own, for example to a group that holds every member of staff.

### A7.1 How a change is accepted: the two-signature rule

The server accepts a change under one of two signatures, according to what the change does.

**A routine change** is accepted under any signature the server trusts, including the automatic merge's (GitHub's web-flow key). A change is routine when, compared with the commit the server last accepted, all of the following hold:
- the only files that differ are `apps/<copy>/backbar-decisions.yaml` files that exist in both commits;
- in each such file, the only values that differ are the digest after `@sha256:` in `image` and in the entries of `services`;
- the image's repository and tag in each changed value are unchanged, so the digest is a new build of an image already granted;
- the set of copies, and the set of services in each copy, are unchanged.

A new digest whose image label asks for more than the copy's grants is still held by the existing check at deploy, and the report names it (A1).

**A platform update** is accepted as it is today: a change that moves only the platform pin, with the values that travel with it, under any signature the server trusts, provided the platform commit passes the server's existing check on where it comes from.

**A widening change** is every other change. It includes a new copy, a removed copy, a grant added, changed or removed, a new tag or repository for an image, `subdomain`, `deploy`, `backbar-server.yaml`, secrets, and any other file in the server repository. A narrowing change, such as a revoked grant, is widening under this rule, because the server cannot judge intent from a diff.

A widening change is accepted only when a commit at or after it carries a good SSH signature from a key in `/etc/ssh/allowed_signers`, and every change after that commit is routine or a platform update. The signed commit may be the change itself, or an empty approval commit made on top of it. A signature from GitHub's web-flow key never accepts a widening change.

**How the server tells the two apart.** The server already verifies, as root, that every commit from the last accepted commit to the new tip carries a good signature from one of its two trust stores (`vps-release verify`). After that check, and before anything is exported:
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
defaults: { max_body: 1m, memory: 256m, pids: 128 }
mail_relay: email-smtp.ap-southeast-2.amazonaws.com:587
sign_in: { service: interlock, idle: 1h, absolute: 7d, role_change: 5m }
```

**Until the file exists.** Until Machine reads `backbar-server.yaml`, each key keeps its present home in the server's inventory, such as `provision_data_class` for `data.class`. Machine moves each key into the file with a check that the two agree.

**The class rule.** An app that is not verified may hold at most `personal`, unless its copy has a health grant. This is a fixed rule with no setting.

**The server's ceiling wins.** A copy's health grant is refused on a server whose `data.class` is below `health`, because the ceiling records what the server was set up to hold.

> **Tool check.** This rule compares a copy's grant with `backbar-server.yaml`.

**Networks.** The sign-in service lists the networks for network readers, in its own configuration. They do not appear here. Machine passes each copy's granted networks to the sign-in service in the roles manifest it already renders, and the sign-in service admits a network reader to a copy only from those networks.

## A9. What the proxy does

The renderer writes one site block for each copy. All of the block sits inside one `route`, so the refusals run first. The renderer writes `scaffold_gateway` as the variable the guards read.

**For every app, at the head of the site:**
- strip these request headers: the method overrides (`X-HTTP-Method-Override`, `X-HTTP-Method`, `X-Method-Override`); the path and request rewriting names (`X-Original-*`, `X-Rewrite-URL`, `X-Override-URL`, every `X-Forwarded-*` header, which the proxy then writes afresh as `X-Forwarded-For`, `X-Forwarded-Proto` and `X-Forwarded-Host`, `X-Host`, `X-Url-Scheme`, `Front-End-Https`, `X-Script-Name`, `X-Scheme`, `X-Envoy-*`, `X-Ingress-Path`, `Base-Url`, `X-Base-Url`, `X-Proxy-Url` and `HTTP2-Settings`); the client-address names (`X-Real-IP`, `Forwarded`, `True-Client-IP`, `Client-IP`, `X-Client-IP`, `X-Cluster-Client-IP`, `CF-Connecting-IP`, `Fastly-Client-IP` and `X-ProxyUser-Ip`); the client-certificate names (`X-Client-Cert*`, `X-Ssl-*` and `Ssl-Client-*`); every header whose name contains `_` or `.`, because CGI, WSGI and PHP give `Remote_User` and `Remote-User` the same variable; and the trusted-identity names that products and sign-in proxies ship with (`X-WEBAUTH-*`, `X-Forwarded-User`, `X-Forwarded-Email`, `X-Forwarded-Groups`, `X-Forwarded-Preferred-Username`, `X-Forwarded-Access-Token`, `X-Auth-*`, `X-Remote-*`, `X-Authenticated-*`, `X-Authentik-*`, `X-User*`, `X-Email`, `X-Proxy-User`, `X-Vouch-*`, `X-Pomerium-*`, `Cf-Access-*`, `X-Ms-Client-Principal*`, `X-Goog-Authenticated-*`, `X-Amzn-Oidc-*`, `X-Preferred-Username` and `X-Token-*`). The list cannot be complete, which is why A3 asks apps built for Backbar to ignore every other forwarding header;
- refuse with 400 a `Host` with any port but 443, beside `strict_sni_host`, so that the app's `Host` and `X-Forwarded-Host` name the copy's own address;
- refuse with 403 a request that carries `Service-Worker` for a script in the root folder, and delete `Service-Worker-Allowed` from every answer (A2.5);
- refuse with 400 a query key that decodes or normalises to `_method` (A3);
- reduce the client's `Connection` header to `Upgrade` on an upgrade request, and remove it otherwise, so that a client cannot name the gate's headers as hop-by-hop;
- refuse with 400 a path outside the app's list, and a dot segment; on a third-party product, also an escape of an unreserved character or of a Unicode look-alike of an ASCII letter (A4);
- refuse with 403 an upgrade unless the joined value of every `Upgrade` line is exactly `websocket`, ignoring case, and its `Origin` is exactly the app's origin. A second line therefore fails the test, because Caddy forwards only the first;
- set HSTS and `nosniff` on every response, whatever the app sends, and delete `Clear-Site-Data`. This rule is written first in the site, so the proxy's own refusals carry the headers too, and a `handle_errors` block sets the same headers on an error a handler returns, such as 413 for a body over `max_body` and 502 for an app that does not answer. Caddy's answers before any handler runs, such as 421 and the 400 for a malformed request, still lack them;
- send any path whose decoded form begins `/_backbar`, in any ASCII case, to the sign-in service, with a body of at most 64 kB, before any declared route;
- find the request's owner against the raw request target, as A3 says: addresses first, then folders from the deepest, then wildcard routes that lie in no folder; within the owner choose the route by method, with a wildcard route inside a folder tried before the folder's own routes, and answer a wrong method 405;
- answer an undeclared path through a gate that asks for a person: 404 to a holder of `user`, and sign-in to anyone else.

**One handler for each group of routes.** Routes with the same `who`, `readers`, `check`, `max_body`, `websocket`, `download` and `card_page` share one handler. The owner's step only records the group in a variable, and the group's handler then runs the steps below once for all its routes. A 300-route app with five roles therefore renders five gates, not 300.

**In the handler of the request's group, in this order:**
- refuse with 403 an unsafe method whose `Origin` is present and not exactly the app's origin, or whose `Sec-Fetch-Site` is present and is not `same-origin` or `none`, unless the route is a webhook;
- unless the route is public, refuse with 403 another site's request that is not a navigation, another site's frame, object, embed or fenced-frame load, and a same-site object, embed or fenced-frame load; a same-site frame load is refused too unless the copy is framable, when the policy's `frame-ancestors` decides. WebKit sends a same-site object or embed load as a frame load (`Sec-Fetch-Dest: iframe`), so in WebKit the same-site object and embed refusal holds only for a copy that is not framable, and on a framable copy `frame-ancestors` decides whether WebKit renders the load;
- cap the body at the route's `max_body`, so that a declared length above it is refused with 413;
- refuse an upgrade unless the route declares `websocket`, and on a third-party product, unless the part is not public;
- refuse a `platform` route with 403;
- check a webhook's secret at run time, so that an empty or missing secret refuses that route and the rest of the server still loads, then delete the check header;
- for a role route, ask the sign-in service (A10.2) and admit only a 2xx whose `Remote-Reader` the route lists, passing a renewal of `__Host-backbar-session` to the browser. Any other 2xx is answered 403, and its body never reaches the browser. Afterwards delete any of the service's headers that it did not send, rather than forward placeholder text;
- pass the request to the app.

Every guard sits inside a `route`, so that its steps run in the order written.

**For every app, on the way back:**
- in every `Set-Cookie` the app sends, collapse white space around each `=` and `;`, blank a header that is not `token=value`, rename the cookie into `__Host-app-`, remove every `Domain`, `Path`, `Secure` and `Priority` attribute, and add `Path=/`, `Secure` and `Priority=Low`. Chromium evicts low-priority cookies first when one site's jar is full, so an app that sets hundreds of cookies no longer evicts the sign-in cookies;
- in every request, pass the app only the cookies named `__Host-app-<token>`, under the names the app chose;
- on a route that allows an upgrade, delete every `Set-Cookie` from the app's 101 answer, because Caddy applies the rename to final responses only. A sign-in renewal that falls on a handshake is dropped too, and the next ordinary request carries it.

These rules keep the app's own `Set-Cookie` headers to its address. A cookie that a page's script sets, and a `Set-Cookie` in a 103 response or a trailer, are beyond them. A10.3 makes the first harmless to the sign-in, and Chromium and WebKit store neither of the others.

**For an app built for Backbar, additionally:**
- delete the app's own `Content-Security-Policy`, `Content-Security-Policy-Report-Only`, `Report-To`, `Reporting-Endpoints` and `NEL`, and add the content security policy built from `browser` (A2.5);
- remove every `Access-Control-Allow-*` header and `Access-Control-Expose-Headers`;
- send download routes as attachments.

**For the whole server:** the global option `servers { strict_sni_host on }`, so that a request whose target names another host is refused with 421.

**The access log.** The proxy's access log never records a webhook's check header. The renderer writes a `format filter` that deletes each copy's check headers from its site's log, with each name in Go's canonical form, a capital after each hyphen, because the log compares names exactly. The log already omits `Cookie`, `Set-Cookie` and `Authorization`.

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
					header_down -Content-Security-Policy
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
					header_down -Content-Security-Policy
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

`<token>` stands for the cookie-name characters ``!#$%&'*+.^_`|~0-9A-Za-z-``, and `<not __Host-app->` for an RE2 alternation that matches a cookie fragment not beginning with that prefix. The separators are doubled first so that each fragment carries its own `;` on both sides, which lets RE2 remove adjacent fragments in one pass without lookahead. The two renewal names after `__Host-backbar-session` are Interlock's current cookies, and the renderer drops them once Interlock sets `__Host-backbar-session` itself.

## A10. The sign-in contract

This contract is what any sign-in service must do for the platform. It stands alone. The bundled sign-in service is one implementation of it, and a server may install another that passes the conformance suite in A10.7.

### A10.1 What the proxy holds, and what the service holds

The proxy holds every rule it can hold by itself: the path, method, size, origin, upgrade, cookie and header rules in A9. The service holds who a person is, which roles they hold, their sessions, and the optional extensions it declares.

### A10.2 The question on every guarded request

The proxy sends `GET /verify` to the service, after deleting any client copies of the headers below. The request carries:
- the browser's `Cookie` header and the original `Host`;
- `X-Forwarded-Method`, `X-Forwarded-Uri` and `X-Forwarded-Proto`, and the client's address as the rightmost `X-Forwarded-For`;
- `X-Auth-App`, the copy's name, and `X-Auth-Role`;
- `X-Auth-Readers`, the kinds of reader the route admits, such as `person,network`;
- `X-Auth-Require: person`, when the route admits people only.

A request without `X-Auth-Readers` admits people only. The proxy always sends it: each route's gate writes it, and the fallback sends `person`.

The service answers in one of four ways.
- **2xx admits the request**, and only when it carries `Remote-Reader` naming one of the kinds in `X-Auth-Readers`. The answer carries `Remote-User`, `Remote-Email`, `Remote-Roles` (every role the reader holds in this copy) and `Remote-Reader` (`person`, `network` or `card`), with the values A3 gives for each kind. It may carry one `Set-Cookie` that renews `__Host-backbar-session`, which the proxy passes to the browser. A 2xx without `Remote-Reader`, or with another kind, is a refusal.
- A request with no session, from a reader the route does not admit, is sent to sign in, as a stranger is. A reader who has a session of a kind the route does not admit, such as a card or a signed-in person, is refused with 403 or the service's denied page and is never sent to sign in, because the hand-off would loop.
- **A 302 or a 403** sends a person with no session to sign in, or tells a signed-in person without the role that they lack it. The request must not reach the app, and the redirect must not loop. "Sent to sign in" means a 302 to `/_backbar/start?rd=<path>` on the same address, and nothing else, because only that path sets the state cookie that step 4 of A10.3 checks.
- **503** means the service cannot read its role data. The proxy relays it.
- **Any other answer, or none,** is a refusal.

The proxy relays every answer other than 2xx to the browser exactly as it is, cookies included.

`Remote-User` is stable. For a person it is an opaque key without a colon, such as `u_` followed by 26 random base32 characters, which the service issues when it creates the account. The service never changes it and never gives it to another account. The service keeps the address and key of each deleted account, and gives an account created later for the same address a new key, unless the service's administrator confirms that it is the same person. A card's value begins `card:`, and a network reader's is empty (A3).

### A10.3 The sign-in cookie on each app address

Each app address holds its own sign-in cookie, `__Host-backbar-session`, with `Secure`, `HttpOnly`, `Path=/`, `SameSite=Lax`, `Priority=High`, `Max-Age` equal to `sign_in.idle`, and no `Domain`. The sign-in host's own session cookie is also a host-only cookie whose name begins `__Host-`. No session cookie is ever set with a `Domain`, so a cookie that a page's script sets on the parent domain is never read as a session. The service compares cookie names exactly, with case. The proxy sends `/_backbar` and everything under `/_backbar/` on every address to the service, before any route the app declares. The service answers these paths, and 404 for any other path under the prefix.

1. **Start.** A person with no cookie on the address is sent to `/_backbar/start?rd=<path>`. The service sets `__Host-backbar-state`, a random value that lasts five minutes, and sends the person to the sign-in host with two query parameters: `rd`, the app's origin, exactly `https://<address>` with no path, and `state`, a hash of the state. The path at the sign-in host is the service's choice. The service may add the hints `rqr`, `rqd` and `rhd`, which the sign-in host may use for its pages. Only `rd` and `state` decide where the person goes and who they are signed in as.
2. **Sign in.** The sign-in host signs the person in, or finds that they already are. It refuses an `rd` that is not one of this server's app addresses.
3. **The code.** The sign-in host sends the person to `/_backbar/session?code=…`. The code works once, lasts a minute, and is bound to the state hash, the app address and one server-side session.
4. **Issue.** The service accepts the code only when the browser's state cookie matches the hash and the `Host` matches the address. It then sets `__Host-backbar-session`, which points to the same server-side session, clears the state cookie, and sends the person to `rd`. A valid `rd` begins with a single `/` that is not followed by `/` or `\`, after one round of decoding, so `//evil.example`, `/\evil.example` and `/%2F%2Fevil.example` are refused and the person is sent to `/`.
5. **Sign-out.** The only sign-out the platform offers is a same-origin `POST` to `/_backbar/sign-out` at the app's own address. It ends the server-side session whether or not the sign-in host's own cookie has lapsed, so every address's cookie that points to the session stops working. A `GET`, or a `POST` from another origin, is refused.

A request that carries the cookie's name twice has no session. A cookie issued for one address is refused on another.

**Renewal.** The service renews `__Host-backbar-session` on the first admitted request after half of `sign_in.idle` has passed since the cookie was set or last renewed, and at no other time. The renewal is one `Set-Cookie` with the attributes above.

### A10.4 Lifetimes, role changes and the second factor

- **Sessions.** The service enforces the idle and absolute limits in `backbar-server.yaml` (`sign_in.idle` and `sign_in.absolute`).
- **Role changes.** A removed role is refused within `sign_in.role_change`, which defaults to five minutes.
- **The second factor.** On a server whose `data.class` is `health`, the service must declare the feature `second-factor`, require a second factor at sign-in, and end an administrator's elevated access a fixed time after the last second factor. Machine refuses a health-class server whose service does not declare the feature. The time limit on elevated access is not a conformance case, because administration is the service's own interface, which this contract does not define; the service states it, and the report marks it S. Which second factor a health-class server requires awaits the owner (B9).
- **Keep me signed in.** The sign-in host offers no choice to stay signed in beyond `sign_in.idle`. Its removal awaits the owner (B9).

**How a service declares a feature.** The service answers `GET /features` on the address where it answers `/verify` with JSON `{"backbar-sign-in": 1, "features": [...]}`, naming any of `network-readers`, `cards`, `directory` and `second-factor`. Machine asks at each deploy, and the conformance suite asks before its cases.

### A10.5 Optional extensions

Network readers, break-glass cards and the directory are optional extensions that a service declares. Where the service lacks one, the app still runs, and a route that needed the extension admits people only. Every text Machine writes into the roles manifest has A2.6's text form, so a label cannot add a line or a field.

- **Network readers.** Machine writes each copy's granted networks into the roles manifest, one line for each copy, with one tab between fields: `@network-grant`, the copy's name, and the networks separated by commas. The service admits a network reader to a copy only from a network granted to that copy, whatever roles its administrator has given the network, and never when the proxy sent `X-Auth-Require: person`.
- **Cards.** The service admits a card only on a route whose role the card holds, and only on an exact `GET` route named with `card_page`.
- **The directory.** The service answers the copy's `DIRECTORY_URL` with the members of the granted groups only, for the bearer of `DIRECTORY_TOKEN`.

### A10.6 The client's address

The service reads a reader's address only from the last value of the last `X-Forwarded-For` line, which the proxy writes. A request with no `X-Forwarded-For` has no address, and the service admits it from no network; it never falls back to the connection's address, which is the proxy's. It ignores `X-Real-IP`, `Forwarded`, `True-Client-IP`, `Client-IP`, `X-Client-IP`, `X-Cluster-Client-IP`, `CF-Connecting-IP` and `Fastly-Client-IP`.

### A10.7 The conformance suite

Each case fails for a service that lacks the property.

1. A holder is admitted with the four headers, and `Remote-Roles` lists all of the reader's roles in the copy.
2. A person without the role never reaches the app, and is not looped.
3. A stranger is sent to sign in: a 302 to `/_backbar/start` on the same address.
4. Two session cookies of one name mean no session.
5. A renewal carries exactly one cookie with the required attributes, `Priority=High` included, and the next request is admitted. The case waits half of `sign_in.idle` and a margin, then expects the renewal on the next admitted request.
6. A cookie issued for one address is refused on another.
7. A return address outside this server's app addresses is refused.
8. A code without the matching state cookie is refused.
9. A sign-out at one address ends the session at every address.
10. The idle and absolute limits hold.
11. A removed role is refused within the bound.
12. A forged `Remote-*` header never reaches the app.
13. On a health-class server, the service requires a second factor.
14. An answer other than 2xx reaches the browser with its cookies.
15. On an address whose app declares `/**`, each `/_backbar/` path is answered by the service and never reaches the app.
16. On a service without network readers, a request from a listed network to a network-reader route is sent to sign in, and is neither admitted nor answered with an error.
17. A network that holds the copy's role but is not granted to the copy is refused.
18. A request with `X-Auth-Require: person` is never admitted by network or card.
19. A request with no `X-Forwarded-For` is admitted from no network. A forged `X-Forwarded-For`, `X-Real-IP`, `Forwarded`, `True-Client-IP`, `Client-IP`, `X-Client-IP`, `X-Cluster-Client-IP`, `CF-Connecting-IP` or `Fastly-Client-IP` does not change the network a reader is judged by.
20. A session cookie that a page sets with `Domain` on the parent domain admits nobody, at an app address or at the sign-in host.
21. A hand-off with `rd` of `//evil.example`, `/\evil.example` or `/%2F%2Fevil.example` sends the person to a path on the app's own address.
22. A `GET`, or a cross-origin `POST`, to `/_backbar/sign-out` ends no session. As its control, a same-origin `POST` in the same run does end the session, so that a service with no sign-out fails the case.
23. `__host-backbar-session` or `__HOST-backbar-session` beside the real cookie neither admits nor counts as a second session cookie.
24. A card, or a signed-in person, on a route whose `X-Auth-Readers` omits its kind is refused with 403 or the service's denied page, and is never sent to `/_backbar/start`. A network reader with no session on such a route is sent to sign in. Every 2xx carries a `Remote-Reader` from that list.
25. A person's `Remote-User` contains no colon and differs from `Remote-Email`, and an account deleted and created again for the same address arrives with a new key.
26. A request without `X-Auth-Readers` admits no network reader and no card.

## A11. The report

For each copy, the report lists what the app can do, one line each, in plain words, marked E, S or A. It never says less than the app can do: a coarse statement is used where a fine one cannot be known.

| Subject | Line | Mark |
|---|---|---|
| A widening change waiting for the administrator's key | "A change is waiting for your approval: adds the app …; grants …. Nothing in it is live yet.", shown first for the whole server | E |
| No administrator key | "No administrator signing key is listed, so this server accepts no new app, grant or setting.", shown first for the whole server | E |
| Health information in an app that is not verified | "Holds health information without record-level checks. Reason: …", shown first | E for the grant |
| A feature the app depends on is missing | "Running without network readers, which it depends on. Readers on the ward network are shown the sign-in page at: /board." The same form serves cards and the directory. Shown at the top of the app's section. | E |
| Data class | "Holds personal information." | E |
| Who may reach it | Each route with its role and methods, or the whole-site rule for a third-party product | E |
| Within the site | "Decides its own access within the site." (third-party products); "Who may read each record is not checked." (connected apps) | A |
| Record access | "Who may read each record is checked." (verified apps) | E |
| Public parts | "These parts are public: …, because …. Only the exact spelling of each path is public." | E |
| Network readers | "Admits readers from these networks, on every route that admits network readers: ward-4." | E |
| Framing | "Cannot be framed by another site in browsers that send fetch metadata", or "May be framed by: …". For a third-party product with public parts: "Its sign-in parts cannot be framed by another site …; its public parts can be." | E |
| Webhooks | "Accepts deliveries at … checked by a shared header", or "…; the sender is not checked by the platform" | E or A |
| Outbound | "Reaches only: …", naming every container that holds the access, such as "Containers web and poller reach only: api.example.org.", or "Unrestricted network access, not seen by the platform." | E or S |
| Refused outbound | "N attempts to other names were refused this week at the egress proxy. A name the app could not look up is not counted." | E, and partial |
| Browser | "Pages may load from: …. A page can still send data elsewhere by navigating or through WebRTC.", or "Sets its own browser policy." | E, or A |
| Email | "Sends email: purpose …" | E for the relay; S for the purpose |
| Retention | "Says it keeps records for …" | S |
| Storage and backup | Each folder, and how it is backed up: "The data in /var/lib/mongo of container db is copied each night with the service stopped; last night it was stopped for 3 seconds.", or "Last night's copy of /var/lib/mongo of container db failed, because the service did not stop within two minutes." A `mariadb` dump with a table outside InnoDB adds: "The app's writes to container db pause while it is dumped each night; last night for 1 second." | E |
| Data not backed up | "The platform does not back up /data of container cache-db. Reason: …", shown at the top of the app's section | E |
| Each protection a container goes without | One line for each, stating its reach, as A5 lists: "Container db runs as root inside its own container. Only Docker's isolation separates it from the server.", "Container db can write anywhere in its own file system, which the platform does not back up.", and one line for each capability held. A container with none of these lines has every protection | E |
| Identity | "The app accepts the sign-in only from the proxy at 10.231.1.2." For a product that reads a trusted header, has a service and does not name `BACKBAR_PROXY_ADDRESS`: "Every container of this copy can sign in to the product as any person.", at the top of the app's section | E, or A |
| Sign-in service limits | "The sign-in service ends an administrator's elevated access … after the last second factor." | S |
| Login | "Has its own sign-in." | S |
| Approval | "Its grants were approved with the administrator's key on 15 December 2026. Updates to its image since then were accepted automatically." | E |
| Cookies | "The app's cookies are kept to its own address. A cookie its own pages' script sets is not. Its cookies are low priority, so Chromium removes them before a sign-in cookie when one site holds too many. Firefox ignores the priority." | E, and partial |

---

