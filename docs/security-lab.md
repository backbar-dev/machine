# The security lab

The security lab is a disposable copy of Backbar's whole sign-in and access
boundary, which runs on a laptop's Docker. It is for an outside reviewer who
wants to examine how people sign in, how each request is admitted or refused,
and how an app decides whose records a person may see. The lab needs no
cloud account and no real domain, and every identity and record in it is
synthetic.

Nobody independent has audited Backbar. The lab exists so that someone can,
and nothing in it is evidence that anyone has.

## Starting and stopping the lab

The lab needs Docker with Compose v2.24 or later (Docker Desktop on macOS,
or Docker Engine on Linux), Go, git, curl and python3. From the root of this
repository:

```bash
make security-lab          # build, start and seed the lab, then print its status
make security-lab-status   # print the addresses, identities and mail again
make security-lab-down     # stop the lab and delete it
```

The first start takes about ten minutes, most of it spent building the two
apps, and a later start takes under a minute. Caddy listens on `127.0.0.1:8443`
only. If that port is taken, set `SECLAB_PORT` for all three commands.
`make security-lab-down` deletes the lab's containers, volumes and server
repo, and keeps the built images and caches for the next start.
`SECLAB_PURGE=1 make security-lab-down` deletes those as well.

The lab's names end in `lab.example.invalid`, which exists nowhere, so they
resolve only through the Chrome command that `make security-lab-status`
prints, or through curl's `--resolve`. The same command accepts the lab's
certificates, which come from Caddy's local certificate authority; its root
is at `.security-lab/server/lab/root.crt` for any other client.

## What the lab holds

| Part | What it is | Pinned by |
|---|---|---|
| Caddy | The scaffold's own Caddy service, `docker/caddy.base.yml` and `docker/run-caddy.sh`, with the routes rendered by `docker/render-caddy-routes.sh` from this working tree | The image digest in `caddy.base.yml` |
| Sign-in gateway | `backbar-dev/interlock`, with its guard catalogue `deploy/auth.caddy`, configured as on a server, with email codes, an authenticator for administrators, passkeys and signed identity | The containment suite's pins: the image digest in `scripts/containment/fixture/apps/auth/docker-compose.yml`, and the catalogue by commit and SHA-256 in `scripts/containment/sources.tsv` |
| Drafts | An app built from `backbar-dev/gas` on vps-app-kit v0.14.0, with records that belong to one person (the "Records that belong to one person" example in the template's RECIPES and its access matrix), and an admin route for its Administrator role | The template's commit and the kit's version in `scripts/security-lab/lab.sh`; the lab's change in `scripts/security-lab/apps/drafts.patch` |
| Noticeboard | An app built from the same template, whose User role every guest who signs in holds | As for Drafts, with no change of its own |
| Lab handbook | A protected static site built from `backbar-dev/block`, with a section that only a signed-in person may open | The template's commit in `lab.sh`; the lab's `site.yaml` in `scripts/security-lab/site/handbook.patch` |
| Mailpit | A mail server that keeps every message and sends none, so that the sign-in codes can be read | The image digest in `scripts/security-lab/fixture/apps/mailpit/docker-compose.yml` |

Both apps check the gateway's signed identity on every signed-in request
with `GATEWAY_ASSERTION=enforce`, and the gateway's public key reaches them
as it does on a server, through the route renderer's mount. Each app was
made the way an author makes one: the template's own `init.sh`, the kit at
v0.14.0, and for Drafts the lab's change, after which the app's own tests,
access matrix included, must pass before its image is built.

Before the gateway first starts, the lab runs the gateway's own `-seed`
with `SEED_ALLOW=lab`, which writes each role and the administrator's
authenticator secret from `.security-lab/server/lab/seed.json` through the
checks the admin pages make. The secret is 160 bits and made afresh for each
lab. Once the lab is running, the member and the administrator each sign in
with a code from the captured mail and save a draft, the member posts a
notice, and the member adds a passkey with the gateway's software
authenticator.

| Identity | What it holds |
|---|---|
| `admin@example.invalid` | The gateway's administrator, who signs in with an email code and then an authenticator code; the Administrator role in Drafts; the User role in the Lab handbook |
| `member@example.invalid` | The User role in Drafts and in the Lab handbook; the User role in Noticeboard as a guest; a passkey, held by the software authenticator |
| `outsider@example.invalid` | No role anywhere, apart from the User role in Noticeboard that every guest holds |

## Signing in

Open an address from `make security-lab-status` in the Chrome profile it
prints, and enter one of the seeded addresses on the sign-in page. The code
arrives in the captured mail at `https://mail.lab.example.invalid:8443/`,
which also answers over Mailpit's API. For the administrator's pages, the
gateway then asks for an authenticator code: the status prints the
administrator's authenticator key and its current code, and
`.security-lab/bin/labctl totp KEY` prints a fresh one.

The member's passkey is held by the gateway's software authenticator
(`passkey/softauthn`), and its credential is kept in
`.security-lab/server/lab/member-passkey.json`, with the private key in the
clear, readable by its owner only. The gateway's `cmd/softpasskey login`
signs in with it, as the status describes. To try passkeys in a browser
instead, open Chrome's DevTools, choose More tools, then WebAuthn, and add a
virtual authenticator that supports resident keys and user verification. The
gateway offers a passkey after a person signs in with a code, and the
virtual authenticator then holds it.

`bash scripts/security-lab/lab.sh smoke` runs the lab's smoke test, which CI
also runs. It signs the member in through a code read from the captured mail
and again with the passkey, reaches Drafts, passes the administrator through
the admin door with a code from the seeded authenticator, and checks the
refusals listed in `scripts/security-lab/labctl/smoke.go`.

`bash scripts/security-lab/lab.sh differential` sends the shared
request-interpretation corpus (`scripts/security-lab/corpus/request-interpretation.tsv`)
through Caddy, the gateway and Drafts, and checks which handler each request
reached and the identity and roles that reached it. The lab's copy of
Drafts carries probe routes for this test alone. The invariants are listed
at the top of `scripts/security-lab/labctl/differential.go`, and the
results are recorded in the regression-mining register
(`docs/assurance/regression-mining`, CRM-001 and CRM-002). Each run writes
its outcomes to the lab's folder. If `SECLAB_BASELINE` names an earlier
run's outcomes, the run also lists every request whose outcome changed.
`lab.sh differential --mutant decode` runs the corpus against a deliberately
broken probe, and `--mutant guard` against Drafts with the user role's guard
on its admin routes; each passes only if the test catches it. CI runs both after the
smoke test. `SECLAB_PROJECT` names the Compose project, so that a second lab
can run beside another.

The owner's reviewer handbook (its cases are HB-001 to HB-032 in the
regression-mining register's `handbook-map.yaml`) adds these checks. Each one
runs with its negative control, which must make the check fail, and an exit
status of 2 means that the harness could not run, which is neither a pass
nor a detection.

| Command | Case | What it checks |
|---|---|---|
| `lab.sh assertions [--expiry]` | HB-007 | From a throwaway container, Drafts admits only a valid signed identity. The control is Drafts in warn mode. |
| `lab.sh network-claim` | CRM-016 | A claimed client address never becomes a listed network. |
| `lab.sh handbook hb009` | HB-009 | Concurrent requests on shared connections are each answered by the intended service for the intended person. |
| `lab.sh handbook hb011` | HB-011 | Signing out ends the session on the gateway, and signing out on every device ends other browsers' sessions. |
| `lab.sh handbook hb012` | HB-012 | Answers that carry an identity forbid a shared cache. |
| `lab.sh handbook hb026` | HB-026 | The static site's signed-in section leaks into nothing that a reader admitted by its network can fetch. |
| `lab.sh handbook hb014` | HB-014 | In a throwaway headless Chrome profile (`browser-history.py`), history and saved copies after signing out or switching accounts. The control is a member who never signs out. It needs Chrome, named by `CHROME`, and a python3 with `requirements-browser.txt` installed, named by `HB014_PYTHON`. |
| `handbook-fixtures.sh hugo` | HB-024, HB-025 | Without the lab, a static build reads nothing outside its sources and fetches from no undeclared destination. The controls are a site that opens every policy, and Hugo 0.168.0, which must fail on the `javascript:` link alone (CRM-013). |
| `handbook-fixtures.sh sqlite` | HB-021, HB-022 | Without the lab, the backup's live SQLite snapshots are consistent and complete under concurrent writes and checkpoints. The control copies the database file with `cp`. |

CI runs every check in this table, with its control, after the smoke test,
and runs `handbook-fixtures.sh` in a job of its own.


## The trust boundaries to probe

Every boundary below is in scope, and each is the same code a server runs.

1. **Caddy and the gateway's guards.** Every gated request passes through a
   guard from the gateway's catalogue, which deletes the identity headers a
   client sends, asks the gateway about the session, the app and the role,
   and copies only the gateway's answer to the app. A reviewer can try
   forged `Remote-*`, `Remote-Assertion` and `X-Auth-*` headers, path
   variants, methods, encodings and cookies, on gated sites and on public
   ones.
2. **The gateway's sign-in.** The gateway sends one-time codes by email,
   limits how often they are sent and tried, and issues the session cookie
   for the whole lab domain. A reviewer can examine the codes, the rate
   limits, the sessions and their renewal, the cookies' attributes, the
   origin checks on every form, the redirect after sign-in, and sign-out.
3. **The administrator's door.** The admin pages need an email code and an
   authenticator code, and every change needs the form's token and a
   same-origin request. A reviewer can try to reach or change roles without
   the authenticator, without the token, or from another origin.
4. **Roles.** The gateway decides each request from the app's role manifest,
   which the route renderer writes from the apps' own snippets. A reviewer
   can try to reach the Drafts admin route as the member, or the Lab
   handbook's signed-in section as anyone who is not a signed-in person.
5. **Signed identity.** The gateway signs each identity it sends for the
   app it names, and both apps refuse a signed-in request whose signature
   does not verify. A reviewer can try to replay an assertion from one app
   at the other, or to reach an app without one.
6. **Records that belong to one person.** Drafts answers a draft that
   belongs to someone else exactly as it answers one that does not exist. A
   reviewer can try to read, list or delete another person's draft by id, by
   form fields that name another owner, or through htmx requests.
7. **The public app and the public routes.** Noticeboard admits every guest
   who signs in, and the public routes of both apps strip identity headers
   with the catalogue's `strip_public`. A reviewer can try to carry an
   identity, or the guard's own headers, through a public route.
8. **The apps' networks.** Each app shares a network with Caddy only, and
   publishes no port. A reviewer with a shell in one container can try to
   reach the other apps, the gateway or Mailpit; `make containment` tests
   the same separation more thoroughly on a hardened virtual machine.

## Known limitations

The lab is the sign-in and access boundary only, and some parts of a server
are deliberately absent or different.

- The host is not in the lab. The CIS hardening, the firewall, the
  egress rules, the memory slices and the audit log are tested by
  `make cis-scan` and `make containment` on a virtual machine, and Docker
  Desktop applies none of them.
- Caddy uses its local certificate authority and port 8443 rather than
  Let's Encrypt and port 443, so certificate issuance, HTTP to HTTPS
  redirects and HSTS preloading are not as on a server.
- The gateway and its catalogue are the containment suite's pins, which can
  trail the gateway's main branch. At the time of writing both are at
  vps-scaffold-auth 47d47e5, which adds `-seed` and the software
  authenticator. The catalogue strips a client's `X-Auth-*` headers on public
  routes (containment finding F7) and a client's `Remote-Tenant`
  everywhere. The pins move when the containment suite's do.
- The apps' images are built on the reviewer's computer from pinned
  commits, so they are not the images a registry holds for a real app.
  Their base images are pinned by digest in the template's Dockerfile.
- The gateway's `-seed` writes the lab's roles and the administrator's
  authenticator directly, so the admin pages' own flows for giving a role
  and setting up the first authenticator are not exercised by the seed; a
  reviewer can still use both. No network ranges, lists, domain groups or
  break-glass cards are seeded.
- Mail goes to Mailpit, which captures it, so delivery, SPF, DKIM and the
  mail provider's own controls are out of scope.
- Every key and secret in the lab is made afresh when the lab starts, and is
  thrown away by `make security-lab-down`. None of them is used anywhere
  else.

## Reporting what you find

Please report a finding through GitHub's private vulnerability reporting on
this repository, as `SECURITY.md` describes, with the boundary it crosses and
the requests that show it. A finding in the gateway's or the kit's own code
is equally welcome here, and will be passed to that repository.

## Related evidence

- The platform's assurance matrix, `docs/17-assurance-matrix.md`, lists the
  evidence for each part of the platform and who produced it.
- The containment suite, `scripts/containment/README.md`, tests what a
  compromised app can and cannot do on a hardened server.
- The gateway argues its own case in `backbar-dev/interlock`, at the
  commit the lab runs, 47d47e5:
  - [security/assurance-case.md](https://github.com/uppertoe/vps-scaffold-auth/blob/47d47e515533a4b1b1c53e2224cedc30be49950f/security/assurance-case.md), which
    argues claim by claim why the gateway can be relied on, and says where
    it cannot;
  - [security/app-identity-contract.md](https://github.com/uppertoe/vps-scaffold-auth/blob/47d47e515533a4b1b1c53e2224cedc30be49950f/security/app-identity-contract.md),
    version 1 of the interface an app behind the gateway relies on, which
    the lab's apps hold the gateway to with signed identity in enforce;
  - [security/defaults.md](https://github.com/uppertoe/vps-scaffold-auth/blob/47d47e515533a4b1b1c53e2224cedc30be49950f/security/defaults.md), the default of every
    security setting the gateway reads, and whether it is the conservative
    choice;
  - [security/asvs/register.yaml](https://github.com/uppertoe/vps-scaffold-auth/blob/47d47e515533a4b1b1c53e2224cedc30be49950f/security/asvs/register.yaml), its
    OWASP ASVS 5.0.0 register, and
    [docs/security-assumptions.md](https://github.com/uppertoe/vps-scaffold-auth/blob/47d47e515533a4b1b1c53e2224cedc30be49950f/docs/security-assumptions.md).
