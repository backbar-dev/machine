# Commissioning by API

This is the maintainers' design for commissioning (induction): taking an
organisation from nothing to a verified, running estate through provider
APIs. The owner set the default stack on 7 December 2026; the research
behind it is `backbar-examples/docs/commissioning-options.md`. The
volunteer's own steps are in `docs/commissioning.md`.

The default stack for an organisation without a developer is three accounts
and one vault:

- **BinaryLane** for the server (Australian, A$4.90 a month for 1 GB);
- **one AWS account in Sydney** for the domain and DNS (Route 53), backups and
  logs (S3 with Object Lock), the gateway's sign-in email (SES) and the
  dead-man heartbeat (a CloudWatch alarm that posts to ntfy.sh through SNS);
- **GitHub** for the repositories;
- **one shared vault** in a password manager (docs/25-handover.md).

Hetzner is for drill boxes only. Healthchecks.io is no longer recommended,
because it closes an account that nobody has signed in to for a year. Once
an estate has two servers, each server also watches the other (#267).

The volunteer's part is to sign up, pay, make one BinaryLane token, approve
the domain purchase, run `aws login` when asked, and scan the ntfy QR codes.
The agent does everything else through the commands below.

## Principles

1. **State is read from the world, not remembered.** Each step's state is
   derived from the providers and the repository each time it is checked, as
   `setup.sh --json` already does. A volunteer can therefore stop halfway and
   carry on the next day, and an estate that is partly set up already is
   adopted rather than rebuilt: the same checks find what exists and the
   commands skip it. Nothing depends on a progress file surviving.
2. **Every command is idempotent and refuses rather than guesses.** A second
   run changes nothing. A resource that exists but that Backbar did not make
   (a server without Backbar's labels, a DNS record with another value) is
   reported and left alone, unless the person names it with an explicit
   `--adopt` or `--replace`.
3. **Nothing is deleted.** No production command deletes a server, a key, a
   zone, a record or a stack. Removing an estate is done by a person in each
   provider's console.
4. **No administrator credential reaches the server or a log.** The
   BinaryLane token is full-account (BinaryLane has no scoped tokens), so it
   is kept in `secrets/recovery.sops`, which is encrypted to the owner and
   recovery keys only and is never rendered on the box. AWS work uses the
   short-lived credentials of `aws login`, and the AWS commands refuse a
   long-lived access key. The only cloud credential on the box is the
   heartbeat's own IAM key, which can do nothing but put one metric.
5. **An outcome is proved, not assumed.** A step is done when its result can
   be observed (the name resolves to the server, the alarm's test message
   arrived at the ntfy topic), and the command records that observation as
   evidence. A command exiting 0 is not evidence.

## The commissioning steps

`setup.sh --json` (#345) lists each step with its id, its state (`done`,
`todo` or `blocked-on-human`), what is missing and the command that settles
it. Commissioning adds these steps after `inventory`; each check is
read-only and safe to run at any time.

| Step id | Done when (checked live) | Command | A person |
|---|---|---|---|
| `binarylane-token` | `BINARYLANE_TOKEN` is in `secrets/recovery.sops` and the API accepts it | `scripts/cloud-server store-token` | Makes the token and pastes it at the hidden prompt |
| `aws-session` | `aws configure export-credentials` gives temporary credentials | `aws login` | Approves the sign-in in the browser |
| `domain` | Route 53 Domains lists the domain, with auto-renew on, or a zone exists for a name registered elsewhere | `scripts/dns-route53.py register` | Types the domain name to approve the purchase, and clicks the registrant verification email |
| `zone` | A public hosted zone for the domain exists and the registry delegates to its name servers | `scripts/dns-route53.py zone --create` | None |
| `server` | A server labelled for this alias exists, is active and has an IPv4 address that matches `ansible_host` | `scripts/cloud-server create` | None |
| `firewall` | The server's cloud firewall rules equal the desired set | `scripts/cloud-server firewall` | None |
| `dns` | Every site host resolves, through public resolvers, to the server's addresses | `scripts/dns-route53.py records` | None |
| `heartbeat` | The heartbeat stack exists, the ntfy.sh subscription is confirmed, and a test alarm reached the topic | `scripts/heartbeat-setup.py enable` (`provision.sh` runs it) | Scans the QR code in the ntfy app |
| `vault` | `check-ownership.py` reports no `missing-vault-item` finding | `check-ownership.py` | Fills the vault |

Then `provision.sh` runs as today. One optional step follows:

| Step id | Done when (checked live) | Command | A person |
|---|---|---|---|
| `directory` (optional) | `directory.py status --json` reports the directory site (a Block site in `sites/directory/`, in the organisation's Label pack, listing the registered apps) as present, or the volunteer has declined it | `make directory HOST=<host> [LINKS=<file>]` (`scaffold/scripts/server/directory.py add`, owned by the ecosystem stream) | Says whether to have one, and on which host |

An optional step carries `"optional": true` in `setup.sh --json`. It never
holds `complete` back, and its state is `todo`, `done` or `declined`. A
decline is recorded in `commissioning/declined.yaml`, so that the step is not
offered again.

The commissioning steps join `setup.sh --json` once #345 has merged. Until
then each command prints its own state with `--json`.

### Evidence

Each command that changes or verifies something writes one JSON file per
step to `commissioning/evidence/<step>.json` in the server repository, which
is committed with the next signed commit:

```json
{"schema": 1, "step": "dns", "checked_at": "2026-12-07T09:30:00Z",
 "holds": true, "method": "resolved every site host through 1.1.1.1 and 8.8.8.8",
 "observations": [{"name": "club.com.au", "type": "A", "want": "203.0.113.7", "got": ["203.0.113.7"]}]}
```

Evidence never holds a credential, a token, a topic name or a personal
detail. It records what was observed, so that a reviewer, or the clean-room
"blank slate" run, can see that each outcome held when it was checked.
Monitor re-checks the observable ones on a schedule (below).

## 1. The server: BinaryLane (`scripts/cloud-server`)

`scripts/cloud-server` builds the drillbox tool (`scripts/drillbox/tool`, Go
standard library only) and runs its `server` commands. It reads
`BINARYLANE_TOKEN` from `secrets/recovery.sops` with sops and passes it to the
tool in the environment, for that process only.

```text
cloud-server store-token                      read the token at a hidden prompt, check it, store it in secrets/recovery.sops
cloud-server create  --alias A --ssh-key FILE.pub [--region syd] [--size std-min] [--ssh-port 22] [--adopt] [--dry-run] [--json]
cloud-server show    --alias A [--json]
cloud-server list    [--json]
cloud-server firewall --alias A [--ssh-port 22] [--dry-run]
```

The tool's contract, which the tests hold it to:

- **Token.** Read from `BINARYLANE_TOKEN` only. It is never an argument (a
  positional argument is refused), never printed, never in an error message,
  and an empty token is refused before any request is sent. It is sent only
  as `Authorization: Bearer …` to `https://api.binarylane.com.au/v2`, or to a
  loopback mock named by `BACKBAR_SERVER_API_ENDPOINT`; any other endpoint is
  refused before a request is made.
- **Provider.** `BACKBAR_SERVER_PROVIDER` selects the adapter; only
  `binarylane` (the default) is accepted. `hetzner` is refused, because
  Hetzner is for drill boxes.
- **Labels.** BinaryLane has no labels or tags. The adapter keeps them in the
  server's cloud-init user data, as a comment line written at creation:
  `# backbar-labels: backbar-alias=A,backbar-server=1` (sorted `k=v`). It reads
  them back with `GET /v2/servers/{id}/user_data`. A server that Backbar did
  not create cannot carry them, and they are never added to an existing
  server. The production label is `backbar-server=1`; `backbar-drill` is never
  set, so the drill reaper never matches a production server.
- **Create** is idempotent. With a server labelled `backbar-alias=A` already
  present, create makes no `POST` and prints that server. With an unlabelled
  server whose hostname is A, create refuses and changes nothing; `--adopt`
  accepts it as the server for A when it is in the region asked for, and does
  not rewrite it. Later `show` and `firewall` runs for that server need
  `--adopt` too, because it carries no labels. Otherwise it validates the region (`syd`, `mel`, `bne`, `per`,
  `adl`) and size (`std-min`, `std-1vcpu`, `std-2vcpu`) against allow-lists,
  reuses an account SSH key with the same public key or uploads one named
  `backbar-<alias>` (never marked default), and creates the server with the
  image `ubuntu-24.04`, `ipv6: true`, outgoing port blocking left on, backups
  off (restic does backups), the label user data and a random 32-character
  root password that is never stored or shown, so that BinaryLane does not
  email one. It waits until the server is `active` with a public IPv4 address,
  then applies the firewall. A timeout reports the server's id and deletes
  nothing.
- **Delete.** No `server` command sends a `DELETE`. The adapter implements the
  drill interface's `DeleteServer` only for a server whose live labels include
  `backbar-drill=1`, and refuses every other server.
- **Firewall** (`EnsureFirewall`). BinaryLane's cloud firewall covers IPv4
  only, allows return traffic of connections the server opened, and keeps
  rules in order. The desired rules are, for the server's IPv4 address `/32`:
  accept TCP to the SSH port, 80 and 443; accept UDP 443 (HTTP/3); accept
  ICMP; drop everything else. The command reads the current rules and
  changes them only when they differ. IPv6 is filtered only by the host's
  own nftables, as on every Backbar server. The rule set replaces whatever
  the server had, so `--ssh-port` must be given again on a server whose SSH
  port has moved, and a port an estate opens in the host firewall
  (`firewall_allowed_*_ports`) is not yet carried into the cloud firewall.
- **Output** (`--json`): `{"provider","id","alias","name","region","size","ipv4","ipv6","status"}`.

Polling intervals come from `BACKBAR_SERVER_POLL_MS` (default 3000), so that
tests run quickly.

After create, the agent writes the address into the inventory with
`inventory-set.py ansible/inventory.yml ansible_host=<ipv4>`.

## 2. DNS and the domain: Route 53 (`scripts/dns-route53.py`)

Python standard library, calling the AWS CLI v2. Every subcommand first
checks the credentials with `aws configure export-credentials --format
process`: an access key id that does not begin with `ASIA`, or no
`Expiration`, is refused with "sign in with aws login", and no Route 53 call
is made. Credentials are never printed.

```text
dns-route53.py zone     --domain D [--create] [--dry-run]
dns-route53.py records  --domain D --ipv4 X [--ipv6 Y] [--host H ...] [--replace] [--dry-run]
dns-route53.py register --domain D --contact FILE [--dry-run]
dns-route53.py verify   --domain D --ipv4 X [--ipv6 Y] [--host H ...]
```

- **zone** finds the public hosted zone named exactly D; two such zones are
  an error. `--create` creates it when missing. It prints the name servers.
- **records** manages A and AAAA (TTL 300) for the apex and each host (by
  default the site hosts in `.generated/caddy/route-access.tsv`), and a CAA
  record at the apex allowing `letsencrypt.org`. The CAA record governs every
  certificate for the domain, so it is added only to a zone that holds
  nothing but its NS and SOA records, or with `--caa`. A record that already holds
  the wanted value is left alone. A missing one is added with the `CREATE`
  action, which Route 53 refuses if someone added it meanwhile. A record with
  another value refuses the whole batch, so nothing changes, unless
  `--replace` is given; then `UPSERT` is used for A, AAAA and CAA only. A
  CNAME at a wanted name always refuses, even with `--replace`, because
  replacing it would need a `DELETE`; a person removes it in the console. No `DELETE` action is ever sent, and NS, SOA, MX and TXT
  records are never touched. A host outside the domain is refused, as is an
  address that is not a global unicast address. A site host in the route
  bundle that belongs to another domain is skipped with a warning.
- **register** buys the domain through Route 53 Domains (`us-east-1`): it
  checks availability and shows the price, then asks the person to type the
  domain name at a terminal (it refuses when stdin is not a terminal, so an
  agent cannot approve a purchase). It registers for five years with
  auto-renew and privacy protection on. The contact file supplies the
  registrant details and, for `.au` names, the `AU_*` extra parameters
  (`AU_ID_TYPE` of ABN, ACN or TM; `AU_ELIGIBILITY_TYPE`), which are checked
  against an allow-list. Route 53 does not sell `.org.au` or `.asn.au`:
  for those names the command explains how to register them with an
  Australian registrar and point the name servers at the zone.
- **verify** resolves each name through public resolvers and writes the
  evidence.

## 3. The heartbeat: CloudWatch through ntfy.sh

`cloudformation/heartbeat.yaml` makes, per server:

- an IAM user `backbar-heartbeat-<server>` whose only permission is
  `cloudwatch:PutMetricData` with the condition
  `cloudwatch:namespace = Backbar/Heartbeat` (no access key in the template);
- an SNS topic, whose policy lets only CloudWatch in this account publish;
- an HTTPS subscription to the ntfy.sh topic, with raw message delivery and
  ntfy's inline template (`tpl=yes`) turning the alarm JSON into a title and a
  sentence;
- an alarm on `Backbar/Heartbeat` `Heartbeat` (dimension `Server`), statistic
  `SampleCount`, period 300 seconds, alarming after three missing periods,
  with missing data treated as breaching and both the alarm and the recovery
  sent to the topic.

The ntfy.sh topic URL is a parameter marked `NoEcho`. It is the only key to
the topic, so it is made by `heartbeat-setup.py` (at least 24 random URL-safe
characters), kept in `secrets/recovery.sops` as `HEARTBEAT_NTFY_URL`, and
written nowhere else in the repository.

Everything is inside AWS's always-free tier: one custom metric and one alarm
per server (ten of each are free), about 8,700 `PutMetricData` calls a month
(a million are free) and a handful of HTTPS notifications.

`scripts/heartbeat-setup.py enable [--server NAME] [--region ap-southeast-2]`
(`setup` is the same without the inventory change and the commit) deploys the stack, creates the IAM user's access key only when the user has
none and pipes it into `set-app-secret.sh --host` (never shown), reads the
subscription's confirmation token from the ntfy.sh topic and confirms it with
`aws sns confirm-subscription --authenticate-on-unsubscribe true` (so a
reader of the topic cannot unsubscribe it), and finally proves the path: it
sets the alarm to `ALARM` with `set-alarm-state`, waits for a new message of
this alarm on the topic, and writes the evidence. CloudWatch also evaluates the
alarm by itself, and can raise it just before the test does. Its message then
counts, because it takes the same way. CloudWatch acts only on a change of
state, so an alarm already in `ALARM` (a new server that is not yet sending)
is first set to `INSUFFICIENT_DATA`, which sends nothing.
`heartbeat-setup.py status --json` reports the step's state read-only. `heartbeat-setup.py qr` shows the topic
as a QR code for the ntfy app.

On the box, the notify role installs `vps-heartbeat` (Python standard
library: one SigV4-signed `PutMetricData` call) with a timer every five
minutes, when `notify_heartbeat_cloudwatch: true`. The unit's
`ConditionPathExists=` is what keeps a drill box silent, because the dynamic
user cannot read `/etc/vps-scaffold`. Its settings come from the
host variables `notify_heartbeat_aws_access_key_id`,
`notify_heartbeat_aws_secret_access_key` (in `secrets/host/vars.env.sops`),
`notify_heartbeat_region` and `notify_heartbeat_server`. The unit runs as a
dynamic user and receives the key through `LoadCredential=`, so the script
never runs as root. A drill box never sends the heartbeat. The heartbeat
satisfies the role's dead-man requirement in place of `notify_deadman_url`.

## 4. The external dependency register

`vault.yaml` and each app's `accounts.yaml` (docs/handover.md) are the register.
For each outside service they name the purpose, who owns it, the vault item,
the renewal date and whether it renews automatically. `vault.yaml` also lists
the estate's `domains`, the credentials kept outside any app's file
(`secrets`), and the GitHub Actions secrets its workflows use
(`workflow_secrets`). `check-ownership.py` warns about anything a server
repository holds that the register does not list; no server repository has a
register yet, so `--enforce-secret-register` stays off.

Three watches send an ntfy alert through the public `backbar-dev/machine`
workflows: the GitHub web-flow key against `deploy_github_webflow_fingerprints`
(weekly), the domains in `docs/external-dependencies.yaml` 60 days before they
expire (weekly), and a moved Actions tag left for 7 days (daily). Nothing on
a server reads the register on a timer, and nothing watches a card's expiry.

### What Monitor verifies, and what it cannot

| Dependency | Observable check | Status |
|---|---|---|
| Domain registration | RDAP expiry date, or `renews` where the registry publishes none (.au) | Built for the domains in `docs/external-dependencies.yaml`; a server's own `vault.yaml` is checked by hand |
| TLS certificates | Each site's certificate is valid for 14 days or more | Built (tls checks) |
| Dead-man heartbeat | The alarm's recovery and test messages arrive at ntfy.sh | Built here (evidence at setup) |
| Card expiry | No provider exposes it, and nothing records it | Not built |
| SES | Sending enabled and quota left (`ses get-account`) needs an AWS credential the box does not hold; checked at commissioning only | Not checkable from the box |
| GitHub App installation | The deploy fetch succeeding is the observation | Built (auto-deploy alerts) |
| Registry pulls | A pull failing alerts already | Built (deploy) |
| Backup bucket | The restic check and the quarterly version drill | Built |
| ntfy delivery | The monthly self-test | Built |
| BinaryLane account standing | Not observable without the full-account token, which the box must not hold | Not checkable |

## Adopting an estate

The same checks run against an estate that is partly set up. A server that
Backbar did not label is adopted with `cloud-server create --adopt`, which
checks its hostname and region and records its id; it gets the firewall but
not labels (BinaryLane cannot add user data to an existing server), so the
evidence file is what ties it to the alias. DNS records with other values
are listed and changed only with `--replace`. An existing zone, stack or
subscription is found and reused.

## What is not confirmed

These points were not confirmed on 7 December 2026, because no BinaryLane
or AWS account was available to test with:

- whether BinaryLane's `ubuntu-24.04` image accepts user data and returns it
  unchanged from `GET /v2/servers/{id}/user_data` (the API reference says
  that user data must be null for an image that does not support it);
- the exact image slug (`ubuntu-24.04` is assumed from the API's naming);
- whether a supplied root password suppresses BinaryLane's password email,
  and its password rules;
- whether a new BinaryLane account faces identity checks, and whether it can
  hold prepaid credit;
- why an unauthenticated `GET /v2/sizes` listed every size as out of stock in
  every region (perhaps it does so for anonymous callers);
- whether ntfy.sh applies inline templates to a body that SNS posts with
  `Content-Type: text/plain` (tested directly against ntfy.sh with sample
  bodies; not yet through SNS);
- how long Route 53 takes to complete a `.com.au` registration, and the
  registrant verification it sends;
- whether Route 53 accepts privacy protection for a `.com.au` name (`.au`
  registries publish little contact detail anyway, and the call may refuse
  the flags).

## The owner's first real test

1. Open a BinaryLane account, make a token named `backbar-commissioning`, and
   run `scripts/cloud-server store-token` in a test server repo.
2. Run `scripts/cloud-server create --alias test-bl --ssh-key ~/.ssh/<key>.pub`
   and check that `show` lists it with its labels; then delete the server in
   mPanel.
3. In the AWS account, run `aws login`, then `scripts/dns-route53.py zone
   --domain <a test domain> --create` and `records`, and
   `scripts/heartbeat-setup.py setup --server test-bl`.
4. Report anything in the list above that turned out otherwise.
