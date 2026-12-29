# How OWASP ASVS 5.0 applies across the platform

The OWASP Application Security Verification Standard (ASVS) lists what a web
application must do to be secure, chapter by chapter, at three levels. On this
platform no single piece of code is "the application". Each request passes
through Caddy, which the scaffold configures, then the sign-in gateway, then an
app that is usually built on the app kit. Each of those meets some
requirements for every app behind it, and leaves others to the app.

This page records which part meets which requirement, how the evidence is
held, and what remains with each app's author. It maps the standard onto the
platform; it is not an assessment, and it claims no ASVS level for the
platform or for any app. The tables below are generated, as the assurance
matrix is (docs/17), so they change when their sources do.

## The source

The requirements are those of OWASP ASVS 5.0.0, from the official
machine-readable release, which the gateway commits verbatim as
`security/asvs/requirements-5.0.0.json` (sha256
`bcdbec214d70abcfad9284a31d4f9e5134305831d628aad3aa85d7e26626cb35`) and
whose test fails if the file changes. The ASVS is © the OWASP Foundation and
licensed under CC BY-SA 4.0. This page cites requirements by their IDs and
paraphrases them; read the standard for the exact wording.

## The three parts

**The sign-in gateway** (`backbar-dev/interlock`) keeps its own register,
`security/asvs/register.yaml`, with an entry for every one of the standard's
345 requirements. Its target is Level 2 in every chapter and Level 3 in the
chapters on authentication (V6), session management (V7), authorisation (V8),
self-contained tokens (V9), cryptography (V11) and logging (V16). Each entry is
automated, reviewed, excepted, not applicable, failed or unverified, and the
gateway's own tests fail when an entry cites a test, file or function that
does not exist. The gateway's `report.md` lists its failures, exceptions and
unverified entries with the reason for each. The summary below counts the
register from the snapshot in `docs/assurance/external.json`.

**The app kit** (`backbar-dev/circuit`) is the Go module every app made from
the template depends on. Its map in `docs/assurance/asvs.yaml` sorts the
requirements it has something to say about into four kinds:

- A requirement met **by construction** is met for every app built on the
  kit, and an app cannot leave it out without a refusal from the router,
  kitlint or the route renderer. Where a server setting must be on, the note
  names it.
- A requirement that is **tested** is one the kit cannot make true, but the
  shared CI checks in each app (kitlint, kitgate, the access matrix or the
  mutation run), so an app that breaks it fails its own CI.
- A requirement that is **partly tested** has one part checked by a test and another part, named in the note, that no test checks.
- A requirement that is the **app's duty** rests with the author. Each one
  appears in the checklist below.
- A requirement that is **excepted** is a deliberate deviation, and the note
  says where the decision is recorded.

**The web layer** is what the scaffold puts in front of every app: Caddy, the
route renderer, the headers it adds to every site, TLS, the strip of
client-sent identity headers, the access log and the log export. Its map uses
the same four kinds. An app not built on the kit leans harder on this layer,
and its extra duties are listed separately in the checklist.

A requirement that neither map lists is neither met nor failed here. It rests
with the app, under the general duty at the end of the checklist.

## Summary by chapter

The gateway's counts cover only the requirements within its target. The kit's
and the web layer's counts cover only the requirements their maps list.

<!-- asvs:summary:begin -->
| Chapter | Gateway, within its target | App kit | Web layer (Caddy) |
|---|---|---|---|
| V1 Encoding and Sanitization | 6 automated, 13 reviewed, 7 not-applicable, 1 unverified | 2 by construction, 3 tested, 1 app's duty | None mapped. |
| V2 Validation and Business Logic | 7 automated, 4 reviewed | 2 app's duty | None mapped. |
| V3 Web Frontend Security | 10 automated, 7 reviewed, 1 not-applicable, 1 fail | 10 by construction, 1 tested, 1 app's duty | 3 by construction, 2 app's duty, 1 excepted |
| V4 API and Web Service | 2 automated, 1 reviewed, 7 not-applicable | 1 by construction | 1 tested |
| V5 File Handling | 2 automated, 5 reviewed, 1 excepted, 1 not-applicable | 2 app's duty | None mapped. |
| V6 Authentication | 11 automated, 10 reviewed, 3 excepted, 23 not-applicable | None mapped. | None mapped. |
| V7 Session Management | 14 automated, 3 reviewed, 1 excepted, 1 unverified | 1 app's duty | None mapped. |
| V8 Authorization | 7 automated, 4 reviewed, 1 excepted, 1 not-applicable | 2 by construction, 1 tested, 1 app's duty | 1 by construction |
| V9 Self-contained Tokens | 4 automated, 3 reviewed | 5 by construction | None mapped. |
| V10 OAuth and OIDC | 29 not-applicable | None mapped. | None mapped. |
| V11 Cryptography | 4 automated, 16 reviewed, 1 excepted, 3 not-applicable | None mapped. | None mapped. |
| V12 Secure Communication | 1 automated, 1 reviewed, 1 excepted, 6 not-applicable | 1 by construction | 4 by construction, 1 excepted |
| V13 Configuration | 2 automated, 6 reviewed, 1 excepted, 4 not-applicable | 3 by construction, 1 tested | 3 by construction |
| V14 Data Protection | 1 automated, 7 reviewed, 1 excepted | 1 by construction, 2 app's duty | None mapped. |
| V15 Secure Coding and Architecture | 4 automated, 9 reviewed | 4 by construction, 1 tested | 1 partly tested |
| V16 Security Logging and Error Handling | 8 automated, 7 reviewed, 2 not-applicable | 1 by construction, 1 app's duty | 3 by construction, 1 tested |
| V17 WebRTC | 7 not-applicable | None mapped. | None mapped. |
<!-- asvs:summary:end -->

## The kit's map

<!-- asvs:kit:begin -->
| Requirement | Status | Evidence | Note |
|---|---|---|---|
| V1.2.1 | tested | `kit cmd/kitlint, the Escaping rule` | Pages are rendered through html/template, which escapes by context. kitlint refuses any conversion that marks text as safe, so an app cannot switch the escaping off. |
| V1.2.4 | app's duty | None yet. | The kit's sqlitex opens the database and runs migrations, but the app writes its own SQL. Nothing in the kit or kitlint checks that values are passed as parameters. |
| V1.2.5 | tested | `kit cmd/kitlint, the Programs rule` | kitlint refuses any way of running another program, so an app has no operating-system call to inject into. |
| V1.3.2 | tested | `kit cmd/kitlint, the Programs and Markup rules`<br>`kit secure.CSP (no unsafe-eval)` | kitlint refuses loading code while the app runs and the htmx and Alpine features that run unescaped content, and the content security policy allows no eval. |
| V1.3.6 | by construction | `kit egress, TestRefusals and TestRedirectToUndeclaredHostRefused`<br>`kit cmd/kitlint, the Network clients rule` | The egress client reaches only the hosts declared in app.yaml, over HTTPS on port 443, never an internal address, and refuses a redirect to an undeclared host. kitlint refuses every other way of making a connection. |
| V1.3.11 | by construction | `kit mail, TestHeaderInjectionRefused` | The mail package refuses a line break in any header. |
| V2.2.1 | app's duty | None yet. | Only the author knows what each field should hold. |
| V2.4.1 | app's duty | `kit secure.Limiter and secure.AddrKey, TestLimiter` | The kit caps the requests an app answers at once and provides a limiter, but the author decides which forms need a limit and what it is. |
| V3.3.1 | by construction | `kit device, TestRoundTripAndAttributes`<br>`kit cmd/kitlint, the Cookies rule` | The device cookie is the only cookie an app may keep. It is Secure and carries the __Host- prefix under TLS, and kitlint refuses any other cookie call. |
| V3.3.2 | by construction | `kit device, TestRoundTripAndAttributes` | The device cookie is SameSite=Lax. |
| V3.3.3 | by construction | `kit device, TestRoundTripAndAttributes` | The device cookie carries the __Host- prefix under TLS. |
| V3.3.4 | by construction | `kit device, TestRoundTripAndAttributes` | The device cookie is HttpOnly. |
| V3.4.3 | by construction | `kit secure.Headers, TestHeadersAndNonce`<br>`kit cmd/kitlint, the Markup rule` | Every response carries a content security policy with a fresh nonce, no unsafe-eval and no unsafe-inline. kitlint refuses markup the policy would break. |
| V3.4.4 | by construction | `kit secure.Headers, TestHeadersAndNonce` | Every response carries X-Content-Type-Options nosniff. |
| V3.4.5 | by construction | `kit secure.Headers, TestHeadersAndNonce` | Every response carries Referrer-Policy same-origin. |
| V3.4.6 | by construction | `kit secure.CSP` | The policy carries frame-ancestors 'none'. |
| V3.4.8 | by construction | `kit secure.Headers, TestHeadersAndNonce` | The app sends Cross-Origin-Opener-Policy same-origin on every response, and Cross-Origin-Resource-Policy same-origin as well. The web layer's entry says which browsers receive the first. |
| V3.5.1 | by construction | `kit secure, TestSameOrigin`<br>`kit router, TestCrossSiteWrites` | The router refuses a write that comes from another site. |
| V3.5.3 | app's duty | None yet. | The router enforces the method each route is registered with, but the author chooses the method. |
| V3.6.1 | tested | `kit cmd/kitlint, the Markup rule` | kitlint refuses scripts and styles loaded from another site, so every asset is served by the app itself. |
| V4.1.3 | by construction | `kit router, TestRepeatedHeaderRefused and TestAnonymousRoutesNeverSeeIdentity`<br>`kit gateway, TestStripHeaders` | The app reads identity only from the headers the gateway sets through Caddy, refuses a repeated or malformed one, and deletes them on public and webhook routes. Caddy strips a client's copies first (the web layer's entry). |
| V5.2.2 | app's duty | `kit secure.LimitBody, TestLimitBody` | The kit caps every request body, at 64 KiB by default. An app that accepts files raises the cap for that route and checks each file itself. |
| V5.3.2 | app's duty | None yet. | The kit does not store files for an app. |
| V7.4.4 | app's duty | `gateway security/asvs/register.yaml V7.4.4` | The gateway's register records this as unverified, because the apps' pages are outside the gateway. |
| V8.1.1 | app's duty | `kit testkit, design-docs/access-matrix.md` | The router writes the level and reason of every route into the generated snippet. The access matrix, which says who may do what within a page, is the author's to write; kitlint warns when an app declares records without one. |
| V8.2.1 | by construction | `kit router, TestRegistrationMistakesPanic and TestAccessMatrix`<br>`kit cmd/kitgate` | The router refuses to start with a route that has no level, and enforces each level in the app as well as in Caddy. kitgate tests the levels through the real Caddy and gateway. |
| V8.2.2 | tested | `kit ownership, TestCheck`<br>`kit testkit, the access matrix`<br>`kit cmd/kitmutate` | For each table declared under records in app.yaml, the ownership package decides which records a person may read or change, the access matrix tests it as six kinds of reader, and the mutation run proves that the matrix would notice a missing check. A table that is not declared has none of this. |
| V8.3.1 | by construction | `kit router, TestAccessMatrix` | The router enforces each route's level inside the app, so the app does not rely on Caddy alone. |
| V9.1.1 | by construction | `kit gateway, TestVerifyRefusals` | With GATEWAY_ASSERTION set to enforce, every gated request must carry the gateway's Ed25519 assertion, and the router refuses one whose signature fails. The default is off, so the server sets enforce in the app's settings. |
| V9.1.2 | by construction | `kit gateway, TestVerifyRefusals` | Only EdDSA with Ed25519 is accepted; any other algorithm is refused. This holds once GATEWAY_ASSERTION is warn or enforce. |
| V9.1.3 | by construction | `kit gateway, TestParseKeySetRefusesSmallOrderKeys` | The keys come only from the key set the platform mounts read-only, and a non-canonical or small-order key is refused. This holds once GATEWAY_ASSERTION is warn or enforce. |
| V9.2.1 | by construction | `kit gateway, TestIssuerAndLifetime` | An assertion is accepted only inside its lifetime, with 30 seconds' allowance for clock difference. This holds once GATEWAY_ASSERTION is warn or enforce. |
| V9.2.3 | by construction | `kit gateway, TestVerifyRefusals` | An assertion issued for another app is refused. This holds once GATEWAY_ASSERTION is warn or enforce. |
| V12.3.2 | by construction | `kit egress, TestRefusals` | The egress client uses HTTPS only, at TLS 1.2 or later, with Go's verification of the server's identity left on. |
| V13.1.1 | by construction | `kit manifest and egress` | Every outside service an app calls is declared in app.yaml, the egress client reaches nothing else, and the kit generates the app's connections page from the list. |
| V13.2.4 | by construction | `kit egress, TestRefusals` | The list of outside services in app.yaml is the allowlist the egress client enforces. |
| V13.2.5 | by construction | `kit egress, TestRefusals and TestRedirectToUndeclaredHostRefused` | The same allowlist covers redirects, which are followed only to a declared host. |
| V13.4.2 | tested | `kit gateway, TestDevBuildAbsent`<br>`kit router, TestDevRouteAbsent`<br>`kit the shared CI's Container job` | The development stand-in exists only in a binary built with the dev tag. The Container job confirms that the published image holds none, and kitlint refuses a development sign-in setting anywhere in the deployment. |
| V14.1.1 | app's duty | `kit manifest` | The kit requires a privacy page for personal or health information, but relies on the author to declare the class truthfully. |
| V14.2.1 | app's duty | None yet. | Caddy's access log redacts token-shaped parts of an address (the web layer's V16.2.5), but only the author can keep personal details out of addresses in the first place. |
| V14.3.2 | by construction | `kit secure.NoStore`<br>`kit router, TestGatedResponsesAreNotCached` | Every response behind a role is marked Cache-Control no-store. |
| V15.1.2 | by construction | `kit the shared CI's Publish job` | The publish job pushes a software bill of materials with every image. |
| V15.2.1 | tested | `kit the shared CI's Checks job (govulncheck)` | govulncheck fails the build on a known vulnerability in code the app reaches. Renovate proposes each new kit release and each new dependency. |
| V15.2.2 | by construction | `kit router, TestShedUnderLoad`<br>`kit secure.LimitBody, TestLimitBody` | Each app answers a limited number of requests at once and caps every request body. Heavy work of the app's own belongs in the jobs queue, which is the author's choice. |
| V15.3.4 | by construction | `kit secure.ClientAddr, TestClientAddr` | The visitor's address is read only from the header Caddy sets. |
| V15.4.2 | by construction | `kit sqlitex, TestImmediateCheckThenWriteAcrossProcesses` | Every transaction begins IMMEDIATE, so a check and the write that depends on it cannot be split, even by a second container on the same file. |
| V16.2.4 | by construction | `kit serve` | The kit writes JSON logs to standard output, which the server's journal and log export carry unchanged. |
| V16.2.5 | app's duty | `kit serve, TestRequestLogRecordsNoPersonalData` | The kit's request log records no personal data. The app's own log lines are the author's. |
<!-- asvs:kit:end -->

## The web layer's map

<!-- asvs:scaffold:begin -->
| Requirement | Status | Evidence | Note |
|---|---|---|---|
| V3.4.1 | by construction | `file docker/render-caddy-routes.sh` | The route renderer adds Strict-Transport-Security (one year, including subdomains) to every site, unless the app sets its own. No test in this repository asserts the header on a response yet. |
| V3.4.3 | app's duty | `file docker/render-caddy-routes.sh` | The web layer sets no content security policy, because only the app knows what its pages load. The kit sets one for every app built on it. |
| V3.4.4 | by construction | `file docker/render-caddy-routes.sh` | The renderer adds X-Content-Type-Options nosniff to every site, unless the app sets its own. |
| V3.4.5 | by construction | `file docker/render-caddy-routes.sh` | The renderer adds Referrer-Policy strict-origin-when-cross-origin to every site, unless the app sets its own. |
| V3.4.6 | app's duty | `file docker/render-caddy-routes.sh` | The renderer adds X-Frame-Options DENY to every site, which browsers still honour, but the requirement asks for the CSP directive, which comes from the app. |
| V3.4.8 | excepted | `file docker/render-caddy-routes.sh`<br>`file docker/tests/test-render-caddy-routes.sh` | Caddy passes an app's Cross-Origin-Opener-Policy on to browsers built on Chromium, and sends the header's default, unsafe-none, to every other browser. A public route sends the default to every browser. The route renderer and the gateway's auth.caddy make this choice. |
| V4.1.3 | tested | `file scripts/server/ci-forward-auth-test.sh`<br>`file docker/render-caddy-routes.sh` | Caddy deletes every client copy of the identity headers before the gateway's answer is copied in, and never passes the session cookie to an app. The forward-auth test checks both against the real guard snippet, and the renderer refuses a proxy block without the strip. |
| V8.2.1 | by construction | `file docker/render-caddy-routes.sh`<br>`file docker/tests/test-render-caddy-routes.sh` | The renderer refuses a site with no role guard unless the site or path is marked public with a reason, and every reason is listed in the generated route-access table. |
| V12.1.1 | by construction | `file docker/Caddyfile.example` | Caddy's default, which the scaffold does not change, allows TLS 1.2 and 1.3 only. No test in this repository checks the protocol versions yet. |
| V12.1.2 | by construction | `file docker/Caddyfile.example` | Caddy's default cipher suites, which the scaffold does not change, are modern AEAD suites with forward secrecy. No test in this repository checks them yet. |
| V12.2.1 | by construction | `file docker/caddy.base.yml`<br>`file ansible/roles/firewall` | Caddy is the only service that publishes ports (80 and 443), and it redirects plain HTTP to HTTPS. |
| V12.2.2 | by construction | `file docker/caddy.base.yml` | Caddy obtains a publicly trusted TLS identity for every site automatically, from a public ACME authority (Let's Encrypt by default). |
| V12.3.3 | excepted | `gateway security/asvs/register.yaml V12.3.3` | Caddy talks plain HTTP to the gateway and to each app over private Docker networks that publish no ports, one per app, by the owner's decision recorded in the gateway's register. The compensating controls are the per-app networks and the header strips. |
| V13.3.1 | by construction | `file docs/13-secrets.md` | Every secret is encrypted with SOPS in the server repo, and rendered root-owned and readable by root alone into the release at deploy. |
| V13.3.2 | by construction | `file docs/13-secrets.md`<br>`file docs/15-release-tree.md` | Each app receives only its own settings file, and Caddy never mounts the repository. |
| V13.4.1 | by construction | `file ansible/roles/deploy-user/files/vps-release`<br>`file docs/15-release-tree.md` | A release is exported with git archive, so the deployed tree holds no .git directory. |
| V15.2.1 | partly tested | `file ansible/roles/vuln-scan`<br>`file ansible/roles/vuln-scan/files/test_vuln_scan.sh`<br>`file renovate.json5` | The scan of every running image is tested - the vuln-scan role runs it daily, and its test, which runs in CI, checks that a fixable critical finding raises an alert once the self-heal grace has passed. Renovate proposes each new image digest from its configuration, and that part is not tested here. |
| V16.2.1 | by construction | `file docker/render-caddy-routes.sh` | Every site writes a JSON access log with the time, the host, the request and the signed-in person. |
| V16.2.5 | tested | `file docker/tests/test-render-caddy-routes.sh` | The access log redacts token-shaped parts of addresses, referrers and redirects, and the renderer's test checks the shapes. |
| V16.4.2 | by construction | `file ansible/roles/log-export` | Logs are exported hourly to an Object-Locked bucket through a key that can write but never delete. |
| V16.4.3 | by construction | `file ansible/roles/log-export` | The same export carries the logs off the server, and alerts reach the operator by ntfy. |
<!-- asvs:scaffold:end -->

## The app author's duties

The app template can link to this checklist, under this heading. An app's author works through it before
the app holds real data, and a reviewer of the app looks for each item in the
app's code and design docs. Each item names the requirement it comes from.

<!-- asvs:duties:begin -->
**Every app built from the template**

- [ ] Pass every value to SQL as a parameter, and never build a statement from what a visitor sent. (V1.2.4)
- [ ] Validate each input on the server against what the page expects, and refuse anything else. (V2.2.1)
- [ ] Put a limit on how often each public form can be sent, with secure.Limiter keyed by secure.AddrKey. (V2.4.1)
- [ ] Make every change through POST, never through a link or a GET request. (V3.5.3)
- [ ] If the app accepts files, check each file's type from its content and its size before keeping it. (V5.2.2)
- [ ] Store an uploaded file under a name the app makes, never the name the visitor sent. (V5.3.2)
- [ ] Show a sign-out link on every page that needs someone signed in. (V7.4.4)
- [ ] Write the access matrix in design-docs/access-matrix.md, saying in plain words who may do what. (V8.1.1)
- [ ] Declare every table that holds people's records under records in app.yaml. (V8.2.2)
- [ ] Declare in app.yaml the class of information the app holds, truthfully, and describe on the privacy page what it holds, who sees it, where it is kept and for how long. (V14.1.1)
- [ ] Keep personal details out of addresses and query strings, and send them in the body of a POST. (V14.2.1)
- [ ] Keep personal details out of the app's own log lines. (V16.2.5)

**An app not built on the kit, as well as the above**

- [ ] Set a Content-Security-Policy on every response. (V3.4.3)
- [ ] Include frame-ancestors in the app's content security policy. (V3.4.6)
<!-- asvs:duties:end -->

Beyond the list, every requirement that neither the gateway's register nor the
two maps above cover remains with the app. The kit's design doc "What the
author decides" describes the decisions the kit cannot make, and a reviewer
should read it beside this list.

## Keeping the page current

To change a map, edit `docs/assurance/asvs.yaml` and run
`python3 scripts/assurance/matrix.py write`, which rewrites the generated
parts of this page and the ASVS counts in docs/17. CI runs
`matrix.py check`, which fails when this page differs from its sources, when
an entry cites a path that does not exist, when an entry has no note or a
claim has no evidence, or when an ID is not a well-formed ASVS 5.0.0 ID.
`matrix.py refresh` reads the gateway's register and the kit again from their
`main` branches, and the weekly drift job fails once either has changed since
the snapshot.

Kit evidence is cited by package, test or tool name and is not checked by CI
in this repository, because CI never reads another repository. Each name was
checked against the kit at the commit in the snapshot when it was written. A
pull request that renames a cited test in the kit should change its entry
here as well.

## What this page does not establish

The maps record where the evidence for each requirement lives; they do not
show that the evidence is sufficient. No person outside the project has
assessed the gateway, the kit or the web layer against the ASVS, and an
independent, source-assisted assessment remains the largest gap in the
platform's assurance (docs/17, the External column).
