# Authentication (email one-time-code)

The scaffold can put a passwordless login wall in front of any app using
[Interlock](https://github.com/backbar-dev/interlock), a small Go
gateway that Caddy asks before each guarded request. Users enter their email,
receive a 6-digit code, type it in, and get a session. No passwords, no passkeys, no third-party identity
provider.

It runs as a normal app under `apps/auth/`, consumed as a prebuilt image from
`ghcr.io/backbar-dev/interlock`. The image is public, so the VPS pulls it
with no credentials.

## How it works

```
browser ─▶ Caddy (app.example.com)
              │  import role "app" "user" ─▶ GET {vars.scaffold_gateway}/verify (auth:8080), naming the app and role
              │                        ├─ holds the role → 200 + Remote-User/Email/Roles → app
              │                        ├─ signed in, no role → the gateway's "no access" page
              │                        └─ no session    → 302 → auth.example.com/login
              ▼
           auth.example.com  ── email → 6-digit code → session cookie (.example.com)
```

- Caddy calls `GET /verify` on every request to a guarded path, naming the
  app and the role the path needs.
- When the person holds that role, the gateway returns `200` with
  `Remote-User`, `Remote-Email` and `Remote-Roles`, which Caddy forwards to
  the app. `Remote-Roles` lists the roles the person holds in that app.
- A request without a session is sent to the login page, and a signed-in
  person who holds no role in the app is shown the gateway's "no access" page.
- The session cookie is scoped to the parent domain, so one sign-in covers
  every app subdomain. The cookie carries only a random token. The gateway
  keeps each session itself and stores only a hash of its token, so a copy of
  the gateway's database cannot be used as anyone's session.
- An administrator can end one session, all of one person's sessions or
  everyone's on the gateway's Sessions page, and the ending takes effect at
  once on every app.

Each app declares its roles in its Caddy snippet, and the gateway's admin
pages decide who holds each one. The guard snippets are in the server repo's
`apps/auth/auth.caddy`, a copy of the gateway's `deploy/auth.caddy`, and the
route renderer lists what each site requires in
`.generated/caddy/route-access.tsv`. The service keeps its state in a small
SQLite file, with no Postgres or Redis.

## Enabling it

The server repo (from `backbar-dev/theatre`) ships the wiring under
`apps/auth/`. It is **opt-in** so an unconfigured server never crash-loops on
deploy.

1. Configure the gateway's settings (`SESSION_SECRET` and
   `DATA_ENCRYPTION_KEY`, each from its own `openssl rand -hex 32`;
   `ADMIN_EMAILS`;
   `TOTP_SETUP_CODE` from `openssl rand -hex 16`, the one-time code with which
   the first administrator sets up an authenticator; and the `EMAIL_*`
   values; `apps/auth/.env.example` lists them all). Who may reach each app is
   set by app roles on the admin pages, not by an email-domain setting. Where they are
   written depends on the server ([13-secrets.md](13-secrets.md)):
   - On a SOPS server, `bash scripts/setup.sh gateway-keys` writes
     `SESSION_SECRET` and `DATA_ENCRYPTION_KEY` into
     `secrets/apps/auth/.env.sops` without showing them, and leaves a key
     that is already set unchanged. For a gateway that has never run, it also
     writes `TOTP_SETUP_CODE` and the key that signs the apps' identity
     assertion ([Signed identity](#signed-identity)). It writes them all in one step. `scripts/new-server run` does all of this, and
     writes the address, the administrator and the email settings too. Write the other settings with
     `set-app-secret.sh`, or edit the file with `sops` on your laptop, then
     commit signed and push. The deploy renders it to
     `apps/auth/.env` on the box, and an edit made on the box is overwritten
     by the next deploy.
   - On a server without SOPS, copy `apps/auth/.env.example` to
     `apps/auth/.env` on the server and edit it there.
2. Uncomment the auth include in the root `docker-compose.yml`:
   ```yaml
   include:
     - scaffold/docker/caddy.base.yml
     - .generated/caddy/networks.yml
     - apps/auth/docker-compose.yml   # ← uncomment this
   ```
3. Re-render the routes (`bash scaffold/docker/render-caddy-routes.sh`) and
   commit `.generated/`. While the include is commented out, the renderer
   leaves the gateway's own site, `auth.{$DOMAIN}`, out of the bundle and
   out of `route-access.tsv`, so Caddy asks for no certificate for it and the
   deploy probes do not check it; the guard snippets in `auth.caddy` are kept
   either way.
4. Point a DNS record for `auth.<your-domain>` at the server (so Caddy can issue
   its certificate), then deploy (`~/deploy` on the server, or
   `docker compose up -d` locally).

The first administrator opens `https://auth.<your-domain>/admin/`, signs in by
email, and gives `TOTP_SETUP_CODE` once to set up an authenticator. The
administration page then opens. An administrator holds no role in an app until
someone gives them one, so the first administrator chooses "Give access" there
before opening an app. This command shows the code on
your computer, and nothing else prints it:

```bash
sops --decrypt --input-type dotenv --extract '["TOTP_SETUP_CODE"]' secrets/apps/auth/.env.sops
```

The code has no expiry date. It stops working as soon as any address in
`ADMIN_EMAILS` has an authenticator, and the gateway records it as used in the
same step that saves that authenticator. It does not work again, even if every
authenticator is later removed. The gateway then logs a warning at each start
until the setting is removed from the file.

`apps/auth/.env` is gitignored and reset to mode 600 by the deploy helper.

The template's `apps/auth/docker-compose.yml` mounts the gateway's restore
guard (`RESTORE_GUARD_DIR=/guard` on the `auth_guard` volume), so that a
restored gateway signs everyone out and repeats the removals made since the
backup. The renderer refuses the setting without its volume. Backups leave
the guard out, and the log export ships only its ledger.
[gateway-restores.md](gateway-restores.md) says what each restore does.

## Protecting an app

An app declares the roles it has and leaves the gateway's admin pages to
decide who holds each one. Guard each `handle` with `import role`, naming the
app, the role its paths need and the app's upstream, and declare every role
other than `user` above the site address:

```caddyfile
# apps/fellows/fellows.caddy
# scaffold-app-label: "Fellowship enquiries"
# scaffold-roles: admin "Administrator"
# scaffold-card-pages: /enquiry "Your enquiry"
enquiries.{$DOMAIN} {
	import error_pages /srv/www/dash
	@public path / /faq /privacy /static/* /healthz
	handle @public {
		# scaffold-lint: open-path -- / /faq /privacy: read before a person signs in
		reverse_proxy fellows:8080 {
			import strip_public
		}
	}
	handle /admin/* {
		import role "enquiries" "admin" fellows:8080
	}
	handle {
		import role "enquiries" "user" fellows:8080
	}
}
```

Caddy sends each request to one `handle`, so here `/admin/*` needs the admin
role, the public pages need none, and every other path needs the user role. Markers describe the app. They sit on comment
lines just above the site address or inside the site block.

- `# scaffold-roles: <role> "<Label>" ...` declares the app's roles beyond
  `user`, which every app has with the label "User". A role name uses
  lower-case letters, digits, `-` and `_`.
- `# scaffold-app-label: "<Label>"` sets the name the gateway's admin pages
  show. Without it, the gateway shows the app name with its first letter in
  capitals and `-` or `_` read as a space.
- `# scaffold-card-pages: <path> "<Label>" ...` lists the pages a break-glass
  card for the app may open. Each must be an exact path that a `user` guard
  or a card-role guard decides, because a card holds only the user role or
  one of the app's card roles.
- `# scaffold-card-roles: <role> ...` names roles that only break-glass cards
  hold. Each must be declared in `scaffold-roles` and must not be `user`. A
  card role guards the pages, or whole sections, that a card should read,
  without the card holding the app's whole User role. Its paths may not
  overlap any other role's.

  | A path guarded by | admits |
  |---|---|
  | `user` | any ordinary role, and a User card; never a card role |
  | a card role | that card role, and any ordinary role |
  | any other role | that role only |

  A card role opens its pages to every ordinary role, so server CI compares
  each pull request with its base (`scripts/server/check-card-roles.sh`),
  looking at who decides each path in every gateway's manifest taken
  together. A path that a card role decides now, but that an ordinary role
  other than `user` decided at the base (or that lies under or over such a
  path), fails, however the change is made: flipping a role, renaming one,
  moving a section under an existing card role, moving the app to another
  gateway, renaming the app, or another app on the same host taking the
  paths. Private paths are matched by app and by host. A section that `user` decided may move to a card role,
  since every ordinary role still reaches it. A new card role is flagged
  with its paths for the reviewer, and a removed one passes. The check runs
  on pull requests, so a server repo should take every change through one.
- `# scaffold-app: <app>` names the app. The marker is optional, and when
  present it must name the app that the site's guards name.

An open path is declared with the same `open-path` marker that any gated site
uses (docs/04), and the gateway shows the text after its colon as the reason.
Access from a named network is assigned on the gateway's admin pages, so a
handle with a network matcher has no place in a site guarded by roles.

> **Requires the auth service enabled.** The guards and the `auth.{$DOMAIN}`
> login site route to the `auth` container. The snippets are always defined,
> so Caddy starts, but guarded routes return `502` until you
> [enable auth](#enabling-it).

> **Trust model.** Apps trust the `Remote-*` headers because only Caddy shares
> each app's proxy network: apps publish no host ports. Every guard deletes
> any client-supplied `Remote-User`, `Remote-Email`, `Remote-Roles`,
> `X-Auth-App` and `X-Auth-Role` before it asks the gateway, and copies the
> gateway's values only when the gateway admits the request, so a client cannot send a forged
> `Remote-Roles: admin` past the guard. Never expose a guarded app directly,
> never put unrelated apps on the same proxy network, and have apps read
> identity from these headers alone.

> **An app that also runs outside Backbar.** WSGI and CGI servers, such as
> Python's `wsgiref`, turn `Remote_Roles` and `Remote-Roles` into one name and
> can join their values. Backbar removes every header with an underscore in its
> name before an app sees the request. On other hosting, the proxy must do the
> same, or the app must drop such headers before its server joins them.

The renderer writes `.generated/caddy/app-roles.tsv`, which the gateway reads
as `APP_ROLES_FILE`. For the example above the file holds these lines, with
one tab between fields:

```tsv
enquiries	user	User	enquiries.{$DOMAIN}
enquiries	admin	Administrator	enquiries.{$DOMAIN}
@label	enquiries	Fellowship enquiries
@source	enquiries	apps/fellows/fellows.caddy
@open	enquiries	/ /faq /privacy /static/* /healthz	read before a person signs in
@path	enquiries	/admin/*	admin
@path	enquiries	*	user
@card-page	enquiries	/enquiry	Your enquiry
```

The paths on each line come from the handle's matcher: an inline path, a
one-line `@name path ...` matcher, or no matcher at all, which stands for
every path the other handles do not name (`*`). A `path_regexp` matcher is
refused, on an open handle as on a guarded one, because Caddy may answer
more paths than the manifest could list. The gateway decides a path by an
exact path first, then the longest prefix, then `*`. Caddy compares handles
by path length only when each has a single path, and otherwise keeps the
written order, so the renderer refuses two handles whose paths overlap
unless both need the same role or both are open. The two rules then always
reach the same decision.

### Adding to the request toward the app

`import role` writes its own `reverse_proxy`, so an app that needs something
added to the request toward it, such as a shared secret in a header, writes
the route out and imports the gate inside it. The renderer counts
`import auth_gate_role "<app>" "<role>"` as it counts `import role`, in the
manifest and in every refusal below.

```caddyfile
	handle /admin/* {
		route {
			import strip_client_identity
			request_header -X-Auth-App
			request_header -X-Auth-Role
			import auth_gate_role "enquiries" "admin"
			reverse_proxy fellows:8080 {
				import strip_auth_cookie
				header_up X-Proxy-Secret {$FELLOWS_PROXY_SECRET}
			}
		}
	}
```

The renderer does not read inside a snippet that the app defines, so the
route must be written out in each guarded handle. The render fails unless
`import strip_client_identity` comes before `import auth_gate_role` in the
same `route` block, so that the `Remote-*` headers a client sends are deleted
before the gate runs.

### A site that serves files or redirects

Two further guards cover a site with no upstream. `import role_gate "<app>"
"<role>"` admits a person who holds the role and lets the site's own handler,
such as a `file_server`, answer the request. `import role_redir "<app>"
"<role>" "<target>"` admits the same person and then redirects to the target.

```caddyfile
	handle /old/* {
		import role_redir "handbook" "user" "https://handbook.{$DOMAIN}/"
	}
	handle {
		import role_gate "handbook" "user"
		root * /srv/handbook
		file_server
	}
```

The gateway's `deploy/auth.caddy` defines both snippets, and each server repo
copies them with the other guards. The renderer counts both as it counts
`import role`, in the manifest, in the route lint, in `route-access.tsv` and
in every refusal below.

`import role_gate_person "<app>" "<role>"` is `role_gate` for pages that a
person must sign in to read even on a staff computer, such as rosters or
staff phone numbers. The gateway never admits a request to it through a
network, and sends a break-glass card to the "no access" page, which offers
sign-in. The gate also opens only when the gateway answers
`Remote-Reader: person`, so an older gateway that does not know the rule
leaves the page shut rather than open.

```caddyfile
	handle /rosters/* {
		import role_gate_person "handbook" "user"
		root * /srv/handbook
		file_server
	}
	handle {
		import role_gate "handbook" "user"
		root * /srv/handbook
		file_server
	}
```

The renderer counts it as it counts `role_gate`. Its row in
`route-access.tsv` carries a third word, `<app> <role> person`, so the table
can show that a network or a card does not open it.

**Release order.** The gateway image that understands `X-Auth-Require` and
sends `Remote-Reader` must be live before any server's `auth.caddy` uses
`role_gate_person`. In the other order the gate stays shut for everyone,
which is safe but leaves the pages unreadable until the gateway is updated.

A public page that greets a signed-in visitor by name may ask `/verify` only
when a session cookie is present, sending `header_up X-Auth-App "<app>"` and
`header_up X-Auth-Role "<role>"`, and serve the page whatever the answer.
Such a handle is an open path: it needs the `open-path` marker and a reason,
and it is not a guard. The render fails if
`X-Auth-App` names an app other than the site's, if `X-Auth-Role` names a
role the app does not declare, or if the site has no role guard.

The render fails, naming the file and line, in each of these cases:

- a guard names a role that the snippet does not declare;
- an app has role guards but none for `user`;
- two site blocks use the same app name, in one snippet or in two, or one
  site guards with two apps;
- a snippet imports an older guard: `protected` or any `protected_*` form,
  `auth_gate` or one of its variants, or a `*_gate` or `*_redir` snippet
  other than `role_gate`, `role_gate_person` and `role_redir`. The gateway no longer accepts
  them, and the error names the snippet;
- a site mixes a role guard with `forward_auth`, which names no app;
- a `route` block sits at the top level of the site, where Caddy runs it
  after every `handle` whatever its path (write it as a `handle`; a `route`
  inside a `handle` is fine, and `import role` at the top level decides `*`);
- an open-path marker sits at the top level of the site, or on a catch-all
  `handle` and names paths other than the whole site (`/*` or `*`), where it
  would open every path that no other handle names;
- in a site whose catch-all is open, a guarded exact path such as
  `/guidelines` lacks `/guidelines/*` (or `/guidelines*`) guarded by the same
  role, so the catch-all would answer `/guidelines/` and the paths below it;
- a `handle`, `handle_path` or `invoke` sits inside a guarded handle, where
  Caddy would run it before the gate (put those paths in a top-level handle
  with a guard of their own; a `route` inside a guarded handle is fine);
- a card page is decided by an open path or by a role other than `user`;
- a handle's matcher is not a path matcher (`path_regexp` included), a path
  cannot be written as an exact path or a prefix ending in `*`, or two
  handles declare the same path;
- a path in one handle falls under a prefix in another (ignoring case, as
  Caddy does) and the two handles decide differently, for example
  `handle /users/*` for `user` beside `@adm path /a /users/admin` for
  `admin`;
- an app-roles marker, `# scaffold-app:` included, sits on a site that has
  no role guard;
- a `# scaffold-app:` marker names an app other than the one the site's role
  guards name.

The auth service reads the manifest once its compose file mounts it, which
the server repos add in this form:

```yaml
    environment:
      - APP_ROLES_FILE=/etc/vps-auth/app-roles.tsv
    volumes:
      - ../../.generated/caddy/app-roles.tsv:/etc/vps-auth/app-roles.tsv:ro
```

The list of groups each app may read from the members endpoint,
`.generated/caddy/member-readers.tsv`, is mounted beside it in the same way
as `MEMBER_READERS_FILE`; docs/04 "An app that reads group members" gives
the lines.

### A public site with protected sections

A site that is public apart from a few sections guards those sections in a
handle of their own and leaves the catch-all `handle` open. The marker on the
catch-all must name the whole site, as `/*` or `*`:

```caddyfile
{$DOMAIN} {
	@gated path /guidelines /guidelines/* /cardiac /cardiac/*
	handle @gated {
		import role_gate "home" "user"
		file_server
	}
	handle {
		# scaffold-lint: open-path -- /*: the homepage and service directory are public
		file_server
	}
}
```

The manifest then holds `@open	home	*	<reason>`, and the guarded handle still
decides its own paths. Each guarded section needs its exact path and its
prefix, as `/guidelines /guidelines/*`, because the open catch-all would
otherwise answer `/guidelines/` and every path below it; the renderer refuses
an exact path without its prefix. The renderer also refuses a catch-all
marker that lists anything narrower than the whole site, and an open-path
marker at the top level of the site, so the open directives belong in the
catch-all `handle`. A card page must sit under a guarded section, not on a
page the catch-all decides.

This shape is meant for a site that Caddy's `file_server` answers, or for an
upstream that reads a path exactly as Caddy matches it. Caddy decides which
handle answers from the path as it arrives, so an upstream that drops a
`;parameter` from a path segment, or reads `\` as `/`, can be asked for a
guarded page by a path that Caddy sends to the open catch-all. Such an app
should keep a guarded catch-all and open only the paths it names.

### Checking the routes

`docker/check-routes.sh` requests every path the manifest declares, without
signing in, and fails if a guarded path is served or an open path is sent to
the sign-in page. Beside each open path it also requests one path that the
open path does not cover, such as `/faq/scaffold-route-check-beside` for
`/faq` or `/static` for `/static/*`, and fails if that path is served without
sign-in. For an open `*` it requests a made-up path,
`/scaffold-route-check-elsewhere`, which must be served without sign-in.
Below each exact guarded path it requests one more, such as
`/guidelines/scaffold-route-check` for `/guidelines`, which must be sent to
sign in. On
the server, from `/opt/deploy`, run:

```bash
bash scaffold/docker/check-routes.sh --connect 127.0.0.1 example.org
```

`--connect` sends the requests to the local Caddy while keeping each host
name, and `--insecure` skips the certificate check for a local Caddy with its
own certificate authority. Only a redirect to `/_backbar/start` on the app's
own host, or to `/login` on the gateway's own host, counts as being sent to
sign in, so an app that sends a visitor to
its own `/login` page fails the check. The gateway's host is taken to be
`auth.<DOMAIN>`; if the server runs it under another name, pass that name
with `--auth-host`, for example `--auth-host auth.example.net`. Run the check from outside any network that the
gateway admits by itself, because a network assignment can grant a role
without sign-in. The check does not yet sign in with each role, since that
needs a test session the script cannot create.

## A second gateway for another domain

A server that hosts two unrelated websites, each managed by its own people,
runs a gateway for each. Each gateway keeps its own sign-ins, admin pages,
roles, settings, sender and access log, and neither can see the other's. A
second gateway costs about 8 MB of memory and needs no change to the
gateway's code.

The second gateway is an app folder named `apps/auth-<name>/`, with the
service named after the folder as for any app. Its snippet names the domains
it serves and its own sign-in site:

```caddy
# apps/auth-quizbot/auth-quizbot.caddy
# scaffold-gateway-domains: quiz-bot.example.com
# scaffold-lint: public -- the sign-in pages for quiz-bot.example.com
auth.quiz-bot.example.com {
	reverse_proxy auth-quizbot:8080 {
		header_up X-Forwarded-Proto https
	}
}
```

The snippet does not repeat the guard snippets: every site uses the one
catalogue in `apps/auth/auth.caddy`, and app guards are written as usual,
`import role "quizbot" "teacher" quizbot:8000`.

The renderer places each site with the gateway whose domain covers its host
(the domain itself or a subdomain, the longest domain winning), and every
other site with `apps/auth`. It writes `vars scaffold_gateway <service>:8080`
into every site block, and the guard snippets send their check to
`{vars.scaffold_gateway}`, so a guard always asks the gateway of its own site.
A site that names no gateway admits nobody. A host written with a
placeholder, such as `{$DOMAIN}`, always belongs to `apps/auth`, so the sites
of a second gateway are written out in full.

Each gateway receives the manifest, member readers and access table of its
own apps alone. `apps/auth` keeps the files in `.generated/caddy/`, and a
second gateway's are written to `.generated/caddy/<service>/`, which its
compose file mounts as `apps/auth` mounts its own:

```yaml
    volumes:
      - ../../.generated/caddy/auth-quizbot/app-roles.tsv:/etc/vps-auth/app-roles.tsv:ro
      - ../../.generated/caddy/auth-quizbot/member-readers.tsv:/etc/vps-auth/member-readers.tsv:ro
      - ../../.generated/caddy/auth-quizbot/route-access.tsv:/etc/vps-auth/route-access.tsv:ro
```

The top-level `route-access.tsv` still lists every site on the server,
because the deploy probes check each one, so the admin pages of `apps/auth`
show the second gateway's sites as well. The server's operator runs
`apps/auth`, so that table is theirs to see.

Copy `apps/auth/docker-compose.yml` and `.env.example` into the new folder,
rename the service, give it its own data volume and backup entry, and set its
own `DOMAIN`, `AUTH_PUBLIC_URL`, `COOKIE_DOMAIN`, `SESSION_SECRET`,
`DATA_ENCRYPTION_KEY` and `ADMIN_EMAILS`
(`bash scripts/setup.sh gateway-keys auth-<name>` generates its keys). A gateway's session cookies belong to one address each, so the browser
never sends one gateway's session to the other's sites. The sign-out mark is
the one cookie for a whole domain (`COOKIE_DOMAIN`). When the second
gateway's domain lies under the first's, as `demo.example.org` lies under
`example.org`, the first gateway's sign-out mark also reaches the second's
sites. The mark carries no identity.

Keep the label `vps-scaffold.deploy.precheck: "-check-config"` in the copied
compose file. The deploy then checks the second gateway's settings with its
new image before it replaces the running gateway, as it does for `apps/auth`,
and leaves the running gateway serving when the check finds a problem (docs/04,
"A pre-deploy check"). A server whose second gateway predates the label adds
these two lines under the service:

```yaml
    labels:
      vps-scaffold.deploy.precheck: "-check-config"
```

The renderer refuses:

- a site whose hosts belong to two gateways;
- a domain that two gateways claim, or a domain written with a placeholder;
- the marker anywhere but in an `apps/auth-<name>/` folder;
- a snippet that sets `scaffold_gateway` itself (reading
  `{vars.scaffold_gateway}`, as a hand-written verify does, is allowed);
- a guarded site, or an app that reads members, whose gateway is not
  enabled; and
- an enabled second gateway while `apps/auth/auth.caddy` still sends the
  check to `auth:8080`.

To check a second gateway's routes, pass its name and sign-in host:

```bash
bash scaffold/docker/check-routes.sh --gateway auth-quizbot \
  --auth-host auth.quiz-bot.example.com --connect 127.0.0.1 quiz-bot.example.com
```

### A demonstration gateway beside the standard one

A server whose class is `public` can run demonstration apps behind a gateway
of their own, which runs the gateway's demonstration build, while
`apps/auth` keeps the standard build. The inventory names that one gateway:

```yaml
          provision_data_class: public
          provision_demo_gateway: auth-demo
```

To set it up:

1. Copy the template, not `apps/auth`, whose settings the demonstration build
   refuses:

   ```bash
   cp -R scaffold/docs/templates/auth-demo apps/auth-demo
   ```

2. Replace `show.demo.test` in `apps/auth-demo/docker-compose.yml` and
   `apps/auth-demo/auth-demo.caddy` with the demonstration's domain, and set
   `DEMO_DOMAIN`. The published demonstration build accepts `backbar.run` and
   `demo.test` there and nothing else, and every address of the gateway must
   lie under it. The examples below use `show.demo.test`, which works only on
   computers that you have told where to find it, because no public DNS answers
   for `.test`. To use a domain of your own, you first need a demonstration
   build that accepts it: add the domain to `Domains` in Interlock's
   `internal/demo/demo.go`, have that change reviewed, build the demonstration
   image from it, and pin that image in `apps/auth-demo/docker-compose.yml`.
3. List the roles of the two shared accounts, `admin` and `member`, for each
   app in `apps/auth-demo/account-roles.tsv`. The template's lines for `club`
   and `requests` are examples. Remove the lines of each app that you do not
   have, because the gateway does not start with a role that no app declares,
   and its check before a deploy does not find this.
4. Put `# scaffold-data-fictional: personal -- <why>` in the snippet of each
   app behind the gateway (docs/04, "What an app may declare"). A copy declared
   in `backbar.yaml` cannot carry the marker, so it cannot stand behind this
   gateway.
5. Run `bash scripts/setup.sh gateway-keys auth-demo`, which writes the
   gateway's keys.
6. Add `apps/auth-demo/docker-compose.yml` and each app to the root
   `docker-compose.yml`, render the routes again, and commit all of it signed.
   `.generated` now holds `site-gateways.tsv`, the gateway of each site.
7. After the deploy, run `sudo vps-host-apply` on the server. It installs the
   reset ("The reset", below), which the inventory's new line asks for. Until
   then nothing removes what visitors enter, and each deploy sends an alert. The
   nightly run installs the reset too, unless automatic host applies are off, on
   hold or waiting for a person (docs/12). In those cases the command applies
   nothing either, and `sudo vps-host-apply --status` gives the reason.

This needs the release tree (docs/15). A server that deploys from a checkout
refuses the declaration, because its checkout has already moved when the check
runs.

An app such as Requests is added as a hand-written `apps/requests/`. Copy
`deploy/apps/requests/` from the app's repository, pin its image by digest,
write its host under the demonstration's domain
(`requests.show.demo.test`), and add this line above its other markers:

```
# scaffold-data-fictional: personal -- <why the records are fictional>
```

Its `scaffold-signed-identity` marker also needs the demonstration gateway's
own `apps/auth-demo/signing-keys.pub`. The image must carry its declaration
in the label that the app's published workflow writes.

Three settings of an app such as Requests must name the demonstration gateway.
Set them with `scripts/set-app-secret.sh`, as for the app's other settings:

- `AUTH_URL`, for example `https://auth.show.demo.test`, is where the
  sign-out link leads.
- `GATEWAY_ASSERTION_ISSUER`, with the same value, is the one gateway whose
  signed identity the app accepts.
- `DEMO_SWITCH_URL`, for example `https://auth.show.demo.test/demo/switch`,
  puts a link in the app's header with which a visitor changes between the
  member and the administrator.

The log of a deploy has a warning when one of them names another host.

An app or a gateway never changes sides under the same name. To move one,
give the copy on the other side an app folder, services and volumes with
names of their own. The deploy then removes the old container, and the old
volume stays. The renderer gives the services, volumes and networks of the
demonstration the label `vps-scaffold.side: demonstration`, in
`.generated/caddy/demo-side.yml`, and whatever has no such label counts as
standard. A first deploy that failed can therefore be tried again as it is.
When the deploy asks for a container to be removed, its data stays in its
volumes, and people cannot use that app until it runs again. Removing a
volume deletes the data in it. A server that is wholly a demonstration cannot
take this form in place, because its `apps/auth` would change sides.

`provision_demo_server: true` is for a server that is wholly a
demonstration. A server sets one of the two, never both.

The deploy refuses the whole release, and the live one stays as it is, when:

- `provision_demo_gateway` is misspelt, names `auth` or a gateway that is not
  enabled, or cannot be read beyond doubt;
- the server's class is not `public`;
- a second gateway that the inventory does not name runs the demonstration
  build;
- an app behind the demonstration gateway carries no marker, or an app has
  sites behind both gateways;
- the server could not renew the data of an app behind the demonstration
  gateway ("The reset", below);
- a route passes requests to anything but the name and port of a service on
  its own site's side (a setting, a variable, an address and a dynamic
  upstream are all refused), or a site in the root `Caddyfile` passes
  requests on;
- a service has an alias or a container name that is another service's;
- a container or a volume of the other side is on the server under a name that
  this release uses, or on the network of one of its apps, however many
  releases ago it came;
- the server deploys from a checkout;
- Docker does not list what is on the server, and this release or the live one
  has a demonstration gateway;
- another gateway's domain lies under the demonstration's domain; or
- the two gateways list the same signing key.

The deploy holds back an app, which keeps the container it has, when:

- any other gateway runs the demonstration build or an image that does not
  say which build it is, or the named gateway does not run the demonstration
  build;
- an app that is not behind the demonstration gateway carries the marker;
- an app's image carries the label `vps-scaffold.side`, on any server, or its
  compose file sets the label;
- services on the two sides share a volume, a network, a mounted file or a
  namespace, or the demonstration gateway mounts anything from outside its own
  folder and `.generated/caddy/auth-demo/`;
- a gateway and a service on the other side hold the same secret;
- a gateway's `DOMAIN`, `AUTH_PUBLIC_URL` or `COOKIE_DOMAIN` lies on the
  wrong side; or
- either gateway sets `COOKIE_INSECURE`.

The server's CI makes the same checks, except the comparison of secrets and
of settings in `.env`, which only the server can read. The deploy does not
give the server's own alert token to the demonstration gateway.

The two sides still share the server, Caddy, its access log and the backup
repository. An app on `demo.example.org` can set a cookie for all of
`example.org`. The gateway's session cookies are protected from this by
their `__Host-` prefix, and an app on the standard side should use the same
prefix for its own cookies. A flawed demonstration app could still sign
people out of the standard side, or lock a browser out of it until its
cookies are cleared.

#### The reset

Visitors to a demonstration share one set of fictional data. The server puts
the original data back at midnight and at midday, UTC, and ends every
session. The inventory can set other times, in UTC:

```yaml
          deploy_demo_reset_times: ["02:00", "14:00"]
```

Each app writes the data itself. Its compose file names the argument that
makes the image do so, as a label on the service:

```yaml
    labels:
      vps-scaffold.demo.prepare: "-demo-data"
```

An app behind the demonstration gateway has one service, one writable volume
and this label. The deploy refuses any other, because the server could not
remove what visitors enter there. What the server asks of the image:

- The server runs the service's pinned image with that argument, as the app's
  own user, with the service's settings and limits, a read-only root and no
  network. An empty folder is mounted where the service's volume belongs. The
  user is the one that the server gives the app, which need not be the
  image's own.
- The app writes its complete database at `SQLITE_PATH`, and any files that
  belong with it. It checks the result, closes the database so that no side
  files remain, and exits with 0 within 60 seconds.
- If the database already exists, or the address is not the app's
  demonstration address, the app writes nothing and exits with an error.
- An ordinary start at the demonstration address, where there is no database
  yet, writes the same data first. The app builds the database under a
  temporary name and, when it is complete, publishes it atomically without
  replacing an existing database, so that a start which was interrupted does
  not stop the next one.

The new data is prepared while visitors are still there. The server then
stops the gateway, stops the apps, exchanges the data, and has the gateway end
every session. When every app is healthy, the server opens the gateway again.
This takes a few seconds, during which visitors see the page for a site that
is being updated. They see the same page while the demonstration is closed.
A site behind the demonstration gateway therefore does not show a page of its
own when Caddy has an error 502, 503 or 504.

Visitors are promised that what they enter is gone after the next scheduled
reset, so the server closes the demonstration rather than break that promise:

- When the new data cannot be prepared, the server tries twice more within
  about half an hour, while the demonstration still runs. If that fails too,
  the server stops the gateway and its apps, sends one alert, and tries again
  every hour. While a deploy is under way, the server waits for the deploy to
  end and then closes the demonstration. When a reset could not begin because
  another job, such as a backup, had the server's lock, the server tries again
  within five minutes, not after an hour.
- Once a scheduled reset has begun to exchange the data, the old data is never
  used again. If an app is not healthy with its new data, or the gateway cannot
  end the old sessions, the demonstration is closed in the same way.
- Only a successful reset opens the demonstration again. Docker does not start
  these containers with the server, and a deploy leaves them as they are while
  a reset is due. `/var/lib/vps-deploy/demo-reset.json` holds the time of the
  last successful reset.
- While the demonstration is closed, the server removes the old data before it
  prepares the new, so that a full volume cannot keep it closed. If the record
  itself cannot be written, the demonstration is closed all the same.

The rest of the server does not wait for any of this. A deploy brings up
everything else, and its checks leave out the sites of a closed demonstration.
The deploy engine treats these services as having no data to protect. It makes
no copy of their data, asks for no person to apply their updates, and rolls a
broken release back whatever became of them. The release decides which services
these are, so an app or an image that only carries the label
`vps-scaffold.side` keeps its protection, and so does an app that moves to the
demonstration from the standard gateway in that release.

If one of these containers stops by itself, the server starts it again within
five minutes.

A deploy that changes the image of one of these apps leaves that app as it is.
A reset follows the deploy at once: the new image writes the data, and the
server replaces the container together with it. A new version therefore need
not accept data that an older one prepared. When the container of an app is not
there, the deploy closes the demonstration until that reset has succeeded, so
an app that was removed and added again starts with new data.
An app that the deploy held back and that has no container is left out of the
reset until a deploy accepts it. This also holds for a deploy that ran before
the reset was installed. The record names these apps. If the record is lost or
could not be written, a reset starts no app that has no container, and it
stops until the next deploy has written the record again. A deploy stops if it
cannot get the lock of the record within 20 seconds, or if it can neither write
nor remove the record.

While the reset is installed, a deploy does not run the pre-deploy check
(`vps-scaffold.deploy.precheck`, docs/04) of an app that it leaves to the
reset, that is one with a new image or without a container. The reset starts
that app without the check. If the app is then not healthy, the demonstration
is closed until a reset succeeds.

A reset waits for a deploy, a backup or a restore to end. It pulls a missing
image before it takes the lock that they share, and limits the time that it
spends on each step, so that the hourly backup is not skipped. Before each step it
checks that the app, the container and the volume belong to the
demonstration, and it stops if it cannot be sure.

To reset the demonstration at once, an administrator runs:

```bash
sudo vps-demo-reset
```

If an app is not healthy with its new data after such a reset, and the next
scheduled reset is not yet due, the server puts the earlier data back and
sends an alert.

The hourly backup leaves out the volumes of the demonstration, its gateway's
included, even when a file in `backup/services/` names one.

## Signed identity

A gateway that holds a signing key sends each guarded request on with a
signed `Remote-Assertion` beside the `Remote-*` headers, and an app built on
Circuit v0.13 or later can check the assertion against the gateway's
public key set. The platform gives the key set to each app whose snippet asks
for it, so the app's compose file carries no mount of its own.

An app that is declared in `backbar.yaml` cannot ask for the key set in version
1, so it does not check the assertion. Every such app that is built for Backbar
takes identity only from the proxy's fixed address, `BACKBAR_PROXY_ADDRESS`
([the specification](../spec/backbar-yaml/v1/README.md), A3).

The gateway's public key set is `apps/<gateway>/signing-keys.pub` in the
server repo, committed in the clear: `apps/auth/signing-keys.pub` for the
first gateway, and `apps/auth-<name>/signing-keys.pub` for a second one. The
seed goes in the server's SOPS secrets as `AUTH_SIGNING_KEY`, and the public
line goes in `signing-keys.pub`.

For a gateway that has none of its keys yet, `bash scripts/setup.sh
gateway-keys` generates the seed and writes the public line, and
`scripts/new-server run` does the same and commits both. Neither command
replaces a signing key that is already set, or adds one to a gateway that has
its other keys. When a gateway has the key and `signing-keys.pub` lacks its
public line, `bash scripts/setup.sh gateway-keys auth --public-line` adds it.
A repository that was copied from another server can also list that server's
key. Remove that line, because the apps accept what any listed key signs.

To give a first signing key to a gateway that already runs, follow the
gateway's README, which says how to generate the key pair.

The gateway checks its key against `signing-keys.pub` as it starts only when
its compose file mounts that file and sets `AUTH_SIGNING_KEYS_FILE`.

To have the key set mounted into an app, put this marker line in the app's
snippet:

    # scaffold-signed-identity -- <why>

The text after ` -- ` is for people reading the snippet. The renderer then
adds a mount to the app's web service in `.generated/caddy/networks.yml`. The
mount gives the app the key set of the gateway that guards its sites,
read-only at `/etc/vps-auth/signing-keys.pub`, which is where the kit reads
it by default (`GATEWAY_SIGNING_KEYS_FILE`):

```yaml
  rota:
    volumes:
      - type: bind
        source: ../../apps/auth/signing-keys.pub
        target: /etc/vps-auth/signing-keys.pub
        read_only: true
        bind:
          create_host_path: false
```

The mount is written in the long form with `create_host_path: false`. Docker
creates an empty directory in place of a missing file for the short form, and
the app would then start with no keys. With this form, a missing file fails
the compose up instead.

The renderer refuses:

- a marker on an app whose gateway has no `signing-keys.pub`, or whose
  `signing-keys.pub` lists no key, is a directory or is a link;
- a marker with a value after it, such as `# scaffold-signed-identity: auth`,
  because the gateway is always the one that guards the app's sites;
- a marker in a gateway's own snippet;
- a marker on an app whose sites belong to two gateways; and
- a marker on an app whose gateway is not enabled.

The renderer warns, and still renders, when an app's compose file mounts
`/etc/vps-auth/signing-keys.pub` itself. Remove that mount from an app that
carries the marker, and add the marker to one that does not.

Two further checks refuse a commit whose rendered mount names a key set that
the commit lacks, each with the app, the gateway and the fix in its message.
`check-server-files.sh` refuses it in CI, and `vps-release prepare` refuses it
on the server before anything is rendered or switched, so the running release
stays in place.

A key rotation changes `signing-keys.pub`, and each deploy recreates the apps
that mount it, because the deploy recreates any service whose mounted files
have changed. The gateway's README gives the order of the three commits.

## Admin two-factor (default on)

Email codes inherit the security of the user's inbox. For the higher-trust admin
tier TOTP is required by default (`TOTP_ENABLED=true` in the template
`apps/auth/.env.example`). Enrolment is **admin-provisioned, never self-service
at login** — otherwise an attacker who only controls the inbox could bootstrap
the second factor. An un-enrolled admin is refused at login and told to ask an
administrator. Bootstrap the first admin from the box (prints the `otpauth://`
URL and setup key once — treat as a secret). Connect as the admin account, because
the deploy account of a restricted-mode server cannot run Docker:

```bash
sudo docker exec deploy-auth-1 /app -totp-enroll admin@example.org
```

Subsequent admins are minted from the `/admin/totp` page by an already
signed-in admin (or the same CLI); `-totp-remove` is the lost-device
break-glass. Enrolled admins are challenged for a code at every login.
Regular users stay code-only.

Use the following summary of sign-in factors in the server's security
plan and at each security review.

- **Host administration:** key-only SSH (possession factor), root login disabled. The
  key has no passphrase. The operator's computer must have disk encryption and
  a screen lock, which protect the key file.
- **Application admin:** email OTP **+ TOTP** — two factors on privileged app
  access (the ISM-1173 / Essential Eight expectation).
- **Regular users:** email OTP, single factor by design — document the
  rationale (clinical usability, no accounts/passwords to phish or reuse) and
  the upgrade path (per-user TOTP or WebAuthn are natural extensions of the
  same service).

Disabling `TOTP_ENABLED` is a documented exception: record it and the reason
in the instance's control matrix (row 5). The provisioning smoke test
(`scripts/post-provision-smoke-test.sh`, docs/03 Step 13) reads
`TOTP_ENABLED` from the running gateway container and fails when the deployed
value is not `true`, so the exception shows up on every run until it is
reversed.

## Local end-to-end test

You can exercise the whole flow locally with self-signed certs and a fake email
backend that prints codes to the log.

```bash
# In a server repo checkout:
cp docker-compose.override.yml.example docker-compose.override.yml

# Enable auth with the log email backend and an insecure cookie (no public TLS):
cp apps/auth/.env.example apps/auth/.env
cat >> apps/auth/.env <<'EOF'
EMAIL_BACKEND=log
COOKIE_INSECURE=true
EOF
# set SESSION_SECRET and DATA_ENCRYPTION_KEY in apps/auth/.env (each from its
# own openssl rand -hex 32), and
# ADMIN_EMAILS / AUTH_PUBLIC_URL / COOKIE_DOMAIN for your local domain.

# The gateway needs a signing key too. This command prints a new one. Put its
# first line in apps/auth/.env as AUTH_SIGNING_KEY, and add its second line to
# apps/auth/signing-keys.pub. Do not commit that line.
docker run --rm "$(sed -n 's/^ *image: *//p' apps/auth/docker-compose.yml)" -gen-signing-key

# Uncomment the apps/auth include in docker-compose.yml, then:
docker compose up -d --build
docker compose exec caddy caddy trust --address unix//run/caddy-admin/admin.sock    # trust the local CA once

# Add a dummy app guarded by role (apps/demo/demo.caddy with
# `import role "demo" "user" demo:3000`), give yourself the demo app's User
# role on the gateway's admin pages, open the app in a browser, request a
# code, and read it from:
docker compose logs -f auth              # [email:log] ... text="... 123456 ..."
# enter the code, and confirm you land on the demo app.
```

The auth service's own unit + handler tests live in the
[Interlock](https://github.com/backbar-dev/interlock) repo and run
in its CI.

## Security summary

- Single-use, short-lived, attempt-capped codes; stored only as SHA-256 hashes;
  constant-time comparison.
- No user enumeration; per-email and per-IP rate limiting.
- Open-redirect safe (post-login target must be https within the server domain).
- `Secure`/`HttpOnly`/`SameSite=Lax` cookies, tight CSP, no inline scripts.
- The gateway keeps every session server-side, so an administrator can end a
  session at once rather than waiting for it to expire. A session lasts
  `SESSION_TTL` (default 2h) and is renewed while the person keeps using it,
  up to `SESSION_MAX_AGE` (default seven days) from sign-in.
- Pin the image by digest (`repo:tag@sha256:…`), as for every image; the
  server repo's `check-image-pins.sh` fails CI on a tag alone.

## Email authenticity (SPF/DKIM/DMARC)

The OTP email IS the login credential's delivery channel, which makes the
sending domain part of the auth system's attack surface: without sender
authentication, a phisher can convincingly spoof "your login code" emails from
your domain. On the domain that `EMAIL_FROM` uses, publish:

- **SPF** — authorize only your actual sender (the SMTP relay in `EMAIL_HOST`):
  `v=spf1 include:<relay-spf> -all`
- **DKIM** — enable signing at the relay and publish its selector key.
- **DMARC** — start with `p=quarantine; rua=mailto:...`, move to `p=reject`
  once the reports are clean.

This also materially improves OTP deliverability — a login email that lands in
spam is an availability incident. Verify after DNS changes with any DMARC
checker; re-check when changing SMTP providers (a stale SPF include silently
breaks both security and delivery). Watch for auth-denial spikes in the weekly
security digest — a burst of 401/429s against the auth host is the signature
of someone probing the login wall.

## Operator alerts from the gateway

A gateway has two operator alerts of its own, both about a group that a feed
fills: the feed needs attention, or it has changed the members. **On a new
server these alerts reach nobody.** The gateway sends them to the address in
`GROUP_FEED_ALERT_URL`, with the token in `GROUP_FEED_ALERT_TOKEN`, and nothing
sets either. It also cannot reach the server's own ntfy, because its outbound
access is limited to the hosts in its `scaffold-egress` marker. If you set up a
feed, look at **Groups** in the gateway's admin pages for the state of the feed.
The page names each feed that has not answered.

The server also prepares `NTFY_URL` and `NTFY_TOKEN` for a gateway, which the
gateway does not read yet. They come from
`/etc/vps-scaffold/gateway-alerts.env`, which the notify role writes on the
server from the server's own settings: the address is
`https://ntfy.<DOMAIN>/alerts` and the token belongs to `gateway-bot`, an ntfy user that may only write to the `alerts` topic (the notify role makes it, and it is not the admin token). The file
is root-only and stays out of the repository and the logs. No compose file
names that path, because the stack gate refuses an `env_file` outside the app's
own folder. At each deploy, `vps-secrets-render` appends the two settings to the
end of each gateway's rendered `apps/<gateway>/.env`, which the gateway's compose
file already reads, as root and with mode 0600 like the rest of the rendered
secrets. When the gateway's own `.env.sops` sets either setting, neither is added.
No per-server setting is needed (docs/12, the notify role's defaults).
