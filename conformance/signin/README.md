# The sign-in conformance suite

The suite tests a sign-in service against the sign-in contract, section A10 of
the `backbar.yaml` definition (`spec/backbar-yaml/v1/README.md`), and runs
each of the 24 cases that A10.7 lists. A server may install any sign-in
service that passes the suite.

The suite drives the service as the platform does. A small fixture server
runs behind the platform's proxy, and a browser or a client makes each
request through that proxy. Some cases also ask the service directly, from a
probe container on the service's own network, so that the service's answer
can be told apart from the proxy's. Chromium and WebKit, through Playwright,
make every request whose result depends on cookies or redirects.

## Running it

The suite needs Docker with Compose, Python 3.11 or later, openssl and
Playwright. Install Playwright and its browsers once:

```bash
python3 -m pip install --require-hashes -r conformance/signin/requirements.txt
python3 -m playwright install chromium webkit
```

Build the service, then run the suite from the root of this repository:

```bash
docker build -t interlock:local ../interlock
INTERLOCK_IMAGE=interlock:local bash conformance/signin/run.sh
```

The suite prints one line for each case, PASS, FAIL or SKIP, with the reason
for a failure or a skip. A case with a part that the suite could not test
prints one line for each part. It exits 1 when any case fails. The evidence for
every case, such as the requests made and the answers received, is written to
the evidence file that the last line names.

`--only 1,5,20` runs some cases only. `--keep` leaves the stack running
afterwards, and prints its work directory. A full run takes about seven
minutes, because cases 5, 10 and 11 wait for a session to renew or expire
and for a role change to apply.

The stack runs as the Compose project `conf5` and publishes three ports on
`127.0.0.1`: 9655 for the proxy, 9656 for the fixture app's record of
requests, and 9657 for the service's captured mail. `CONF_PROJECT`,
`CONF_PORT`, `CONF_HITS_PORT`, `CONF_MAIL_PORT` and `CONF_NET` (the first
three parts of the private network's address) change these. The suite
removes its containers, its volumes and its work directory when it ends.
The work directory holds the service's throwaway secrets, and only the
person running the suite can read it.

The **Sign-in conformance** workflow runs the suite against an Interlock
commit when started by hand from the Actions tab. It is not a required
check.

## What the suite starts

- **The fixture server**, `fixture/fixture.json`. The server is health-class,
  and its `sign_in` settings are short, so that the limits can be watched.
  It holds three copies at `alpha`, `beta` and `gamma` under the domain
  `conformance.localhost`. `alpha` is an app built for Backbar, with routes
  for people, network readers and cards. `beta` and `gamma` are third-party
  products that declare `/**`. Three networks are listed: `here`, which is
  the suite's own address as the proxy sees it, `far`, and `dock`, which is
  the probe's own address. The fixture names which copies grant each network,
  and which roles each network holds.
- **The fixture app**, `fixture/echo.py`. One app answers for every copy. It
  returns the request it received as JSON, and records every request, so a
  case can tell whether a request reached the app.
- **The proxy**, Caddy 2.11.9 with a configuration rendered for the fixture.
  Until Machine's renderer can render `backbar.yaml` (build order item 4),
  the stand-in in `proxy/standin/` renders it: the revision 12 bench renderer,
  cut down to its rendering functions. Any other renderer can take its place
  through `CONF_PROXY_RENDER`, a command that is given the fixture and a
  directory, and writes a `Caddyfile` there. The suite reads nothing else of
  the proxy.
- **The probe**, a container on the service's network that sends a request
  to the service exactly as written, such as two `X-Forwarded-For` lines or
  none.
- **The service**, from `services/<name>/`.

The browsers reach the addresses on port 443, as on a server. A forward proxy
inside the suite sends their connections for names under the domain to the
published port, and refuses every other name.

## Adding a service

A service lives in `services/<name>/`, which holds four files.

- `compose.yml` adds a container named `signin` that listens on port 8080 of
  the `edge` network, and anything else the service needs.
- `prepare.py` writes the service's settings for the fixture: the roles, the
  people, the networks and the `sign_in` limits.
- `start.sh` seeds the service's data and starts it.
- `adapter.py` defines the class `Adapter`, which `suite/base.py` describes.
  A10 says what the service answers, but not how a person types an address
  into the service's own pages, nor how an administrator removes a role or
  issues a card. The adapter does those things, and the suite judges every
  result from what the proxy and the browsers see.

`run.sh --service <name>` then runs the suite against it.

## Interlock

The Interlock adapter catches the sign-in codes with Mailpit and seeds
Interlock with its own `-seed`. Interlock reads no `backbar-server.yaml`, so
`prepare.py` writes the `sign_in` limits as Interlock's own settings, and
writes each copy's granted networks to the roles manifest as `@network-grant`
lines. Case 11 removes a role by writing Interlock's store, as the admin
pages would. The suite reads the service's features from `GET /features`
before its cases, as A10.4 says. Cases 18 and 24 print two lines each, a and
b, for network readers and for cards.

Interlock runs as an ordinary server for every case but 13. On a
health-class server Interlock admits only a sign-in made with an approved
passkey, and only Chromium's virtual authenticator can make one. For case
13 the adapter restarts Interlock with `DATA_CLASS=health` and
`PASSKEYS_ENABLED=true`, and restarts it as before afterwards. The case's
control stores a passkey setup code as the admin pages would. A person then
signs in with an emailed code on a phone, enters the setup code, adds a
passkey and signs in with it.

`baselines/` keeps the result of each recorded run, one file for each
service and commit.
