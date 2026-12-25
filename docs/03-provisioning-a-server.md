# Provisioning a Server

A full walkthrough from creating a VPS to a hardened, Docker-ready server.

## The one command: `scripts/new-server`

Run `scripts/new-server` at a terminal, and have your password manager open.
The first run stops once it has made the recovery key, so that you can save
the key.

```bash
scripts/new-server init        # save your answers in new-server.answers.yaml
scripts/new-server run         # start or resume setup
```

An assistant can prepare the answers file. `scripts/new-server example`
prints a complete, commented answers file, `scripts/new-server schema` prints
its JSON Schema, and `scripts/new-server check FILE` lists every problem in
it at once. `scripts/new-server questions --json` gives the same questions as
data, so an assistant asks the person exactly these and writes the file.
`run --answers FILE --json` prints one JSON event per line and ends with a
result object (`schema --events` gives its schema).

Every question also has a flag named after its id (`--domain`,
`--owner-email`, `--server existing --ip ...`, `--server hetzner --location
... --type ...`, `--aws-profile`). An answer comes from its flag first, then
from the answers file, then from the question's default.
At a terminal, `run` asks for missing answers.
Without a terminal or with `--json`, a missing answer stops the run with
`answer-missing` and the missing ids. The person at the terminal still
enters passwords and confirms that the recovery key is safe. No secret is ever
a question or a flag: the Hetzner token is read from a file
(`hetzner_token_file`, or `HCLOUD_TOKEN_FILE`), and the password for an SMTP
server other than Amazon SES is typed unseen at the terminal during `run`.

`run` derives everything else. It makes the laptop's age key if there is
none, the recovery key, the administrator and deploy SSH keys, and ntfy's
password and alert token, through the `setup.sh` steps below; every secret
goes into SOPS and none onto a command line. The run that makes the recovery
key always stops, whatever its flags; the next run deletes the key file once
the person confirms it is in the password manager (`--recovery-key-stored`).
On a Mac the administrator key gets a random passphrase that only the login
keychain holds (`ssh-add --apple-use-keychain`), and the SSH alias loads it
from there; elsewhere `init` asks the person to choose one. The deploy key,
whose sudo runs only the deploy wrapper, has none. It creates the server at Hetzner when asked,
hands it a first host key in its cloud-init and pins that key, or, for an
existing server from any provider, pins the key it presents (checked against
the fingerprint, when one is given) and puts the administrator key on root.
Use `scripts/new-server run --dry-run` before you start. The dry run checks
the protection on `main`. If you gave an AWS CLI profile, the dry run checks
the profile and its region, and Amazon SES when SES is to send the email. If
you asked for a new Hetzner server, the dry run also checks the Hetzner Cloud
API token. A new setup with `--server existing` uses the IP address you
supply. The dry run changes nothing at AWS or Hetzner.

`new-server` works some answers out, and `init` does not ask for them. It
offers Route 53 only when the AWS account holds the hosted zone that serves
the domain. For an existing server it asks the server which SSH authentication
methods it accepts, tries at most one key, and asks the person only when that
does not settle the matter. Sign-in codes come from `auth@` at the domain,
unless the SMTP server refuses that address.

An earlier server for the same domain leaves access keys and backups in the
AWS account that a new repository cannot use: access keys for the users `<alias>-backup`,
`<alias>-log-writer`, `<alias>-ses-smtp` and `backbar-heartbeat-<alias>`, whose
secrets AWS shows only once, and backups under a password that only the
earlier repository holds. `run` stops with `aws-leftovers` and names them,
before it buys a server. An interrupted run can leave a key behind in the same
way. It reuses the log bucket and the Amazon SES domain, whose MAIL FROM name
and DMARC policy it keeps.
Some providers set up a user such as `ubuntu` in place of root. Give that user
as `login_account`. `run` uses it once, to give the administrator key
access to root, and passes `--provider-account` to `provision.sh`. Image
verification then expects that account, and stage 6 deletes it, its files and
its sudo rights, once `vps-access-guard check --sign-in` has proved that `admin`
can sign in. It also stops cloud-init from creating accounts, because cloud-init
would otherwise make the account again on a new instance ID, as after a restored
snapshot. A rule for the account in `/etc/sudoers` itself stops the run until a
person deletes it. If the account needs a password, `ssh` and `sudo` ask for it at the
terminal themselves.

If the server at the same address was installed again, `run` stops with
`host-key-mismatch` until the old entry is removed from `known_hosts`.
`provision.sh` follows the same rule when you run it yourself: it records the
host key of a server that this computer does not know, shows the fingerprint,
and stops when the recorded key has changed.

`run` records its progress for one alias and one address. A run for another
address starts again from the first step on the server. If `run` has already
created a server at Hetzner and the domain in the answers changes, it stops
with `server-has-another-name`. `run` reads the domain's alias from the labels
that it gave the server, `backbar-server` and `backbar-alias`. If a recorded
server no longer has them, `run` stops with `server-without-labels`.

When the domain changes, `run` removes the inventory settings that belong to the
earlier server, such as its CloudWatch alarm and its monitoring check, and names
those that a person must add again. The other settings stay.

Before `run` buys or makes anything, it looks up every site's A, AAAA and CNAME
records, and for Amazon SES the MX, TXT and CNAME records of `mail.<domain>`.
If a hostname already resolves to another address, or cannot be looked up,
`run` asks whether any service still uses the record. Without a terminal it stops with
`dns-names-in-use`. A hostname in `deploy-probes.skip` is served elsewhere on
purpose, so `run` neither checks it nor asks for a record for it.

When a provider gives a root password, `run` first needs to know that the
server is the person's own: from `host_key_fingerprint`, or from the person,
who compares the fingerprint at the terminal and types `same`. Otherwise it
stops with `host-key-unconfirmed`.

The sign-in service needs an SMTP server, because every first sign-in needs
an emailed code. If you leave `smtp_host` empty, `run` sets up Amazon SES
under the same AWS profile, and Amazon emails the administrator a link that
lets that address receive codes. To use another service, give its SMTP server.
`run` asks for the username and the password at the terminal, unseen, and
stores both encrypted. It then signs in to that service once to check them
and the sender address, and sends no email. The server's firewall lets email
out on port 587 only, so `new-server` accepts no other port. The sign-in
service does not start until an app declares its roles, so a repository that
switches the service on with no such app stops with `sign-in-no-app` before
anything is bought.

`run` writes a backup service for each enabled app that holds data, the
sign-in service included. Without an AWS CLI profile it sets no backups up, so it
stops before a purchase unless the repository already holds those files. The
final check fails while the sign-in data is in no backup service's
`BACKUP_PATHS`, or while nothing is backed up. `run` then stops with
`not-backed-up` and gives the command that sets the backups up. The final
check also needs a recent backup of every service in storage, and makes one
when there is none. If that backup fails, `run` stops with `backup-failed`.

Outbound access is limited on a new server, so `run` also adds the SMTP
server to the `scaffold-egress` marker in `apps/auth/docker-compose.yml` and
renders it. If the server cannot be added, `run` stops with
`mail-relay-refused` before anything is bought. Without that marker,
`apps/auth/deploy.sh` would stop the whole first deploy.

The server's own ntfy has no public route, so a new server sends its alerts to
the ntfy.sh topic that the heartbeat already uses. `run` stores that address,
encrypted, as `notify_fallback_url`, and writes `notify_phone_titles: true` into
the new server's entry in `ansible/inventory.yml`. ntfy.sh receives the server's
hostname and the title of each alert, never its text. The server keeps the full
alert in its journal and in its own ntfy. To read it, run
`ssh <alias> sudo journalctl -t vps-notify -n 50`. When ntfy.sh does not answer,
the server tries again every ten minutes for a day. `run` ends with an alert that
the finished server sends itself, and reads it back from ntfy.sh. An existing
server sends titles to ntfy.sh only while its own ntfy does not answer, until
you add the setting to its entry. The person subscribes
with `scripts/heartbeat-setup.py qr`, which `run` shows at a terminal before it
sends a test alert and asks whether the alert arrived. The person can go on
without one. Without AWS there is no such topic, and
early alerts wait on the server.

`run` writes the backup settings for each enabled template app that holds
data (ntfy, and the sign-in service when it is enabled) from
`backup/services/<app>.env.example` into
`secrets/backup/services/<app>.env.sops`. Do not write those files by hand
before the first run. A later run never changes a repository password.

If you leave `aws_profile` empty, `run` checks the log destination, the
heartbeat monitor, the backup settings and their required settings before it
buys a server, and `init` and `check` report the same gaps.
The check uses the server's inventory and the names of populated settings
in `secrets/host/vars.env.sops`. A hosted monitor's ping address can also
come from `deadman_url`. An empty profile skips AWS setup, including backup
setup. The final checks still apply.

It writes the tracked inventory and checks it with `check-inventory.sh`,
writes the SSH alias (`~/.ssh/backbar/<alias>.conf`, included from
`~/.ssh/config`), commits only the files it wrote, signed, sets or shows the DNS records,
pushes that commit by its SHA through provision's own guard and push
(`push_rekey_commit`, below, with its pull-request path for a protected
`main`), and then runs `provision.sh`, which stays the one path below it.
Before creating anything, it checks the protection on `main` and tries a
dry push to the intended branch. If `main` is protected, it checks the
provisioning branch even for an administrator. Required approvals still
apply to the pull request. It refuses to start over changes to those files
that it did not make. An
address that cannot be a rented server's (loopback, private, link-local,
reserved or documentation) is refused with the other answers. Missing DNS records do not hold the run up. Caddy waits for them
(below), and the run ends with the list of hostnames that are not ready yet.
The server then finishes by itself and sends an alert. After it, the same
command shows how to sign in for the first time, and repeats no stage. `run`
says that the sites answer only when every hostname resolves only to the server and
this computer trusts each site's TLS certificate. `new-server` asks 1.1.1.1 and 8.8.8.8 whether a
hostname resolves to the server, never this computer's own resolver. An AAAA
record with another address counts as missing, because Let's Encrypt prefers IPv6. A rerun
continues where the last one stopped, and `--dry-run` writes the inventory
for reading and changes nothing else.

A person starting from a bare Mac follows Theatre's `SETTING-UP.md`, which
`scripts/new-server guide` prints from the strings file. Its first command is
`scripts/new-server setup-laptop`, which installs the tools with Homebrew
(it prints Homebrew's own install command if Homebrew is missing, and the
apt and pipx commands on Linux). `init` shows, under each question that needs
something from outside, where to find it. Every stop's action ends with the
exact command to run next, filled in from the run's own answers file and
flags.

Each stop has a stable code, one sentence and one action, all of them in
`scripts/server/new-server-strings.yaml` with every other string the command
shows. The codes a person meets most are `signing-passphrase` (run `ssh-add`
on the signing key), `recovery-key-unconfirmed` (store the key, then rerun
with `--recovery-key-stored`), `email-password` (rerun in a terminal and type
the SMTP username and password), and `image-finding` (read the report, then rerun with
`--image-findings-reviewed`). Theatre's `RUNBOOK.md` has the full table.

### A server that is ready before its DNS records

Asking Let's Encrypt for a certificate before the DNS records exist can only
fail. Let's Encrypt allows five failures an hour for each hostname, and each start
of Caddy uses up one or more. `sudo vps-dns-arrival hold <IPv4> [IPv6]`, run
before the first deploy, therefore makes Caddy wait. While
`/etc/vps-scaffold/dns-waiting` exists, Caddy makes its own certificates and
asks no certificate authority for anything, however long the wait and however
often it restarts. The deploy's probes still test every site.

`vps-container-watch.service` runs `vps-dns-arrival check` every five minutes.
The check asks 1.1.1.1 and 8.8.8.8 for each site's A and AAAA records. When
every hostname resolves only to the server, it starts Caddy once without the hold,
waits for the certificates, runs the probes and sends an alert that the server
is ready. If a site has no certificate an hour later, it sends an alert that
says so. If a hostname still does not resolve only to the server after a day, or the check itself has
been failing for a day, it sends an alert that says why. Each of these alerts
is repeated once a week. The check leaves out the hostnames in
`deploy-probes.skip`, and waits for the bare domain only when the server has a
site there. A server that has already deployed is never held.
`docker/tests/test-dns-arrival-acme.sh` shows the certificate requests against
Pebble, Let's Encrypt's test server.

`provision.sh` runs `vps-dns-arrival hold` on every new server, before its first site play,
because an automatic deploy can follow that play at once. After the first
deploy it asks the server to check. If the records are in place, the server
gets its certificates then and the run goes on. If not, the run still goes on:
the final check prints `[WAIT] waiting for DNS` in place of the tests that need
the public hostnames, and the run ends well. `sudo vps-dns-arrival status` says
`waiting`, `certificates`, `fault` (a site did not pass the deploy's probes, and an
alert has named its hostname) or `done`. Never continue past a browser's
certificate warning while the server waits.

The rest of this document is the reference: what `new-server` and
`provision.sh` do, step by step.

## Before you start: `scripts/setup.sh`

Your server repo ships `scripts/setup.sh`, a checklist of everything the
provisioning needs, in order. It changes nothing on its own. Each run reports
the steps that are done and gives the exact next action for the first one
that is not. Steps that need an account, a purchase, a passphrase or a
decision are marked for a person; an assistant working through the list
stops at those and asks.

```bash
bash scripts/setup.sh            # the checklist; exits 0 when everything is in place
bash scripts/setup.sh signing    # SSH commit signing for this repo (you type a passphrase)
bash scripts/setup.sh gateway-keys   # the sign-in gateway's keys and setup code, generated unseen into SOPS
bash scripts/setup.sh ntfy-password  # ntfy's admin password and alert token, generated unseen into SOPS
bash scripts/setup.sh --json     # the same checklist as one JSON object, for an assistant
```

An assistant reads `--json` rather than the printed checklist. Each step has
an `id`, a `state` of `done`, `todo` or `blocked-on-human`, the messages
that say what is `missing`, a `remediation` with the exact `command` where
the step has one and the `doc` that explains it, and `human` with `why` when
a person must act. `next` names the first step that is not done, and the
exit status is the checklist's: 0 when every step is done, 3 while one is
pending. An assistant does the `todo` steps and stops at a
`blocked-on-human` step to ask the person, giving them the `why`.

The order is deliberate. Commit signing comes first, because every commit to
the server repo should be signed and the server can be told to refuse one
that is not. The encryption keys come next, because every secret is
encrypted as it is written. The step for the gateway's keys also asks for
`AUTH_SIGNING_KEY` and for its public line in `apps/auth/signing-keys.pub`
([Authentication](07-auth.md), "Signed identity"). The data class comes before the VPS is bought,
because it decides where the VPS may be hosted (Step 1).

## Fast path — `scripts/provision.sh`

Once the checklist passes, `scripts/provision.sh` chains every step below —
image verification and bootstrap → AWS → secrets to the server's key → deploy key → hardening →
backups → first deploy → alerting → recovery set → strict verify — into one
idempotent command:

```bash
scripts/provision.sh --dry-run <host>    # preview every stage and list every failed gate
scripts/provision.sh <host>              # <host> = your inventory alias
```

The preflight checks everything at once and lists every gate that fails, and
`--dry-run` carries on past them to preview each stage. A dry run still reads
the box over SSH where it can, so that its plan matches the box.

The preflight takes a few seconds and changes nothing. It reads the inventory
as Ansible does (a list written as a string is refused), runs the assert and
fail tasks of the bootstrap, image verification and site plays and their roles
on the laptop against the inventory (so a missing `deploy_admin_public_key` is
refused here, not nine minutes into image verification), checks the laptop's
tools and versions, the syntax of every play, a task delegated to the laptop,
that the signing key signs without a prompt, `gh`'s scopes, `git push
--dry-run --no-verify`, that `sops` decrypts every file under `secrets/`, and the server's
SSH port. Once a login to the server exists, it also checks the server's
Ubuntu release, memory, disk and its route to the Ubuntu archive, GitHub and
the image registries. Root's key is tried at most once in a run, and only
when the deploy login fails on a server that this clone has not yet
bootstrapped, because a bootstrapped server refuses root and each refused
sign-in counts towards fail2ban's ban. Once a bootstrap is recorded (in the
clone's git directory, `backbar-provision-bootstrapped`), a rerun never tries
root's key again, and a preflight that has already found a fault tries nothing.
Each check has its own time limit, and a check that outlives it is stopped and
reported with what it was waiting for, such as the signing key waiting for a
touch or a passphrase. A real run holds a Mac awake with `caffeinate` until it
ends. On Linux the script cannot do this, so start it under
`systemd-inhibit --what=sleep:idle` and keep the lid open, because that command
does not prevent the suspend that closing the lid causes. If `systemd-inhibit`
reports `Access denied`, as it does for a user signed in over SSH, prevent the
computer from suspending in its power settings, and start the script without it.

The longest stage, the first site play (stage 6), runs on the server itself.
Once the run says that this computer may sleep or disconnect, you can close
the laptop. Run the same command later to follow the play and finish the
remaining stages. If the play failed, that command says so and names the
task. Correct the cause, then add `--retry-first-run` to the command.

The server reads its settings for that play from `ansible/inventory.yml` and
`secrets/host/` on `main`. The preflight therefore refuses a new server whose
repository has no `ansible/inventory.yml`, and names any setting in
`ansible/hosts` that differs from them. Stage 6 stops before it starts the
play if `main` does not have this clone's copy of those files.

The run prompts for the root credential on the first bootstrap only, and only
if the provider gave a root password. The image is verified in the same call
(Step 4), so the password is asked for once. If the verification report has a
finding, the run stops before bootstrap; read the report, then re-run with
`--image-findings-reviewed`. The new server is trimmed in the site play
(docs/08, "Least functionality: the trim"). Two GitHub steps follow
bootstrap, and the run takes both itself:

- It puts the server's age key into `.sops.yaml`, re-encrypts every file
  under `secrets/` to it, commits, and pushes the commit to `main`. The run
  pushes only a fast-forward of `main`, and only when every commit it would
  push is one the run made: the re-key, the inventory seal or the heartbeat
  for this host, signed and committed by you. Any other local commit, or a
  `main` that has moved on, stops the run with nothing pushed. Where the
  inventory lists `deploy_allowed_signers`, each signature is verified
  against that list. If `main` is protected, the run opens a pull request
  from this repository, asks GitHub to squash-merge exactly the commit it
  checked, and waits up to ten minutes. After the merge, the run stops if
  the files on `main` differ from that commit. If the pull request has not
  been merged within ten minutes, the run turns its auto-merge off, stops
  and names it. Squash-merge the approved change. If the provisioning
  branch remains, check that its tip is the reviewed commit before
  deleting that branch. Then re-run the same command.

  Without `gh`, first check that the pull request shows the same head
  and the squash on `main`. Run `git fetch origin main`. Check that
  `origin/main` is that squash, `git status --short` is clean and
  `git diff --exit-code HEAD origin/main` shows no changes. Stop if any
  check fails. Otherwise, from `main` save your current branch under
  an unused name (`git branch -m saved-rekey`), then run
  `git switch -c main --track origin/main` before resuming provision.
- Bootstrap makes a read-only deploy key on the server. The run registers it
  on the repository with your `gh` sign-in, then reads it back from GitHub
  and refuses to go on unless GitHub reports it as read-only. A key that
  GitHub reports as able to write is removed from the repository, and the
  run stops. Stage 6 copies the key to root's configuration, so this step
  comes before it.

The deploy key needs the GitHub CLI, signed in (`gh auth login`) as an
administrator of the server repository. If `gh` is missing or the account is
not an administrator, the preflight says so, and the run stops at the deploy
key with the `gh` command that registers it. Run that command, or add the key
under the repository's **Settings, Deploy keys** with "Allow write access"
unticked, then re-run the same command.

No plaintext secret is copied to the server: the box renders its own `.env`
files from `secrets/` at every deploy. Wire the AWS buckets in the same pass
with `--aws-backup-bucket/--aws-backup-user` and
`--aws-logs-bucket/--aws-logs-user` (needs an AWS administrator profile via
`--aws-profile`). DNS must point at the server before the run: the preflight
resolves every site host in `.generated/caddy/route-access.tsv` and refuses
one that answers with any other address. `--skip-dns-check` is for a
migration whose DNS still points at the old server.

`provision.sh` builds the server straight onto the release tree
([15-release-tree.md](15-release-tree.md)): root fetches, verifies and
exports each signed commit, and the box never holds a checkout. The inventory
therefore sets `deploy_repo_url` (Step 2), and `provision.sh` refuses an
inventory that turns the release tree off. It connects as the inventory's
`ansible_user` with the inventory's key. A new server is provisioned in
restricted mode from the start, with signed deploys and a dedicated admin key,
because those are the defaults, and Step 14 has nothing left to do.

The manual step-by-step below is the reference — what `provision.sh` runs in
order, and the fallback when a stage needs hand-holding. Every command is run
from the server repo root, where `ansible.cfg` applies the transport settings
for a slow or lossy link.

## Step 1 — Create a VPS

Decide first what the server will hold, because that decides where it may be
hosted, and neither the region nor the disk can be changed once the VPS
exists. Record the decision in the inventory as `provision_data_class`:

| `provision_data_class` | The server holds | Hosting |
|---|---|---|
| `public` | nothing about identifiable people | any region |
| `personal` | names, email addresses, rosters and the like | any region the organisation's privacy obligations allow; record it in `compliance/hosting-jurisdiction-record.md` |
| `health` | identifiable health information | the disk encrypted at rest, and a region that the health-record rules which apply to you allow (an Australian region under Australian rules); record both in `compliance/hosting-jurisdiction-record.md` before provisioning |

Under `health`, administrators also sign in with a second factor (TOTP, on by
default in the gateway). `provision.sh` refuses `health` without the hosting
record. Copy the [hosting record](templates/hosting-jurisdiction-record.md)
to `compliance/` in the server repository and fill it in.

At your hosting provider:

1. Choose **Ubuntu 24.04 LTS**.
2. Choose the region the table above allows. If the data class is `health`,
   choose a provider and plan whose disk is encrypted at rest, and keep the
   provider's statement of it for the hosting record.
3. Choose the size from the apps the server will run. The smallest size the
   scaffold supports is 1 GB of memory, and one production server serves its
   apps on 955 MB. A server with several database-backed apps needs more:
   another production server runs on 2 GB. A 512 MB server is not yet supported; the
   measurements below say what would have to change first.
4. **Paste your SSH public key** when prompted — this is how you'll connect:
   ```bash
   cat ~/.ssh/id_ed25519.pub
   # Copy the output and paste into the provider's SSH key field
   ```
5. Note the server's IP address once it's created, and point an A record for
   the domain and each site host at it. Leave the records unproxied (no CDN
   or "orange cloud"), and add no AAAA record unless it holds the server's own
   IPv6 address: Caddy requests a certificate for every site when it starts.

Test that you can connect as root:

```bash
ssh root@YOUR_SERVER_IP

# If you see a shell prompt, you're in. Type `exit` to return.
```

> If you can't connect, check the provider's firewall/security group settings.
> Port 22 must be open.

### The 512 MB floor, measured

A trimmed server was measured on 6 December 2026 at 512 MB of memory and one
vCPU (Lima on Apple Silicon, arm64), keeping the scaffold's zram and
encrypted swap. Two profiles were measured. The first ran Caddy, the sign-in
gateway, ntfy and one small Go app from the app template, and the second ran
the same without the gateway. A request through Caddy was timed every second
throughout.

- **At rest,** each profile used about 225 MB, leaving about 225 MB
  available, with 60 to 80 MB in zram. The containers' own memory was small:
  Caddy 11 MB, the gateway 12 MB, ntfy 11 MB and the app 3 to 5 MB. Docker
  and containerd together held about 110 MB, and the gateway added only
  about 25 MB.
- **The nightly host apply** (the site play run by Ansible on the server)
  took four to six minutes, peaked at 336 MB used with 118 MB available,
  and moved about 1 GB through swap. Requests stayed under 65 ms.
- **The weekly CIS scan** peaked at 360 MB used with 93 MB available, for
  under a minute.
- **A deploy that recreated every container** took 11 to 13 seconds and lost
  one request while Caddy restarted.
- **An unattended-upgrades run with nothing to install, and a small backup,**
  barely registered.
- **AIDE** read every file for 15 to 17 minutes on each of four scans (three
  daily checks and one re-baseline), with the check itself peaking at about
  160 MB. The first of the four scans stopped the server after seven
  minutes. The journal ends without a shutdown, and the server booted again
  three minutes later, which is what the kernel's hung-task panic and the
  panic guard do together; arm64 keeps no crash record, so that cause is
  inferred. Memory was not exhausted at the time (about 125 MB available,
  nothing killed), so the server most likely stalled on I/O while AIDE read
  every file and the system swapped. The other three scans completed, and
  requests stayed under 0.4 s throughout them.

The test laptop was itself short of memory during the runs, which may have
lengthened the stall, so the AIDE result is a warning rather than a verdict.
512 MB is possible with the following reductions, and is not dependable as
the scaffold ships:

- AIDE watches a narrower set of files, or checks weekly rather than daily.
- The site play runs from the laptop rather than by the nightly host apply
  (`host_auto_apply: false`), which keeps Ansible's controller off the
  server.
- The weekly CIS scan stays off.
- Container memory limits are set to what the apps use (64 MB each was
  ample here) rather than the defaults, which add up to more than the
  server has.

The heavy jobs are already scheduled apart, so scheduling needs no change.
Until a 512 MB server has run a fortnight with these reductions and without
a stall, 1 GB remains the floor.

## Step 2 — Create an inventory file

In your server repo, create the inventory from the example:

```bash
cp ansible/hosts.example ansible/hosts
```

`myserver` is just an example alias. Rename it if you like, but use the same
alias consistently in your inventory file, `~/.ssh/config`, and SSH commands.

Edit it:

```ini
[servers]
myserver ansible_host=YOUR_SERVER_IP provision_data_class=personal deploy_repo_url=git@github.com:yourorg/server-myserver.git deploy_admin_public_key="ssh-ed25519 AAAA...admin admin@laptop"

[servers:vars]
ansible_user=admin
ansible_ssh_private_key_file=~/.ssh/id_ed25519
ansible_python_interpreter=/usr/bin/python3
```

`deploy_repo_url` puts the server on the release tree
([15-release-tree.md](15-release-tree.md)), which is how every new server
deploys. Restricted mode and signed deploys are the defaults and need no
setting. The inventory must set a `deploy_admin_public_key` that differs from
the deploy key, and `deploy_allowed_signers` lists who may sign commits; the
tracked inventory example (`scaffold/ansible/inventory/inventory.example.yml`)
shows each one. In an INI inventory such as `ansible/hosts`, write the signers
as a list in square brackets with no quote marks outside them, for example
`deploy_allowed_signers=["you@example.org ssh-ed25519 AAAA..."]`; a value
wrapped in outer quotes is read as one string and the play refuses it. The
preflight refuses anything weaker unless the inventory
declares a named exception with a reason (08-security-model.md, "Declared
access exceptions").

`ansible/hosts` is gitignored. On a server that keeps its secrets in SOPS
([13-secrets.md](13-secrets.md)) the inventory is also stored encrypted in
`secrets/recovery.sops`, which is what a rebuild reads it back from.

## Step 3 — Install Ansible dependencies

If you haven't already:

```bash
python3 scaffold/scripts/install-collections.py
```

## Step 4 — Verify the image, then run the bootstrap playbook (once, as root)

The image is verified first, before anything is built on it. Image
verification keeps only Ubuntu's official APT sources and keys, reinstalls
every package from the archive and checks it, lists anything the image added,
and gives the server new SSH host keys and a new machine-id, which it pins in
your `known_hosts` ([08-security-model.md](08-security-model.md), "Image
verification"). Both plays connect as root:

```bash
ansible-playbook -i ansible/hosts scaffold/ansible/image-verify.yml scaffold/ansible/bootstrap.yml \
  -e ansible_user=root -e image_verify_mode=full
```

The report is written to `reports/image-verify-<host>-<date>/report.txt`. If
it has a line starting with FLAG, the run stops before bootstrap. Once each
finding is understood, run the same command again with
`-e image_verify_findings_reviewed=true`; the reinstall is not repeated.

Bootstrap then creates the `deploy` and `admin` users and installs base
packages.

Expected output: a series of green `ok` and yellow `changed` lines. No red
`failed` lines.

> **If your provider gave you a root password instead of SSH key access:**
> ```bash
> ansible-playbook -i ansible/hosts scaffold/ansible/image-verify.yml scaffold/ansible/bootstrap.yml \
>   -e ansible_user=root -e image_verify_mode=full --ask-pass
> ```
> You'll be prompted for the root password.

**What this does:**
- Sets the server's host name to its name in the inventory (or
  `vps_hostname`, if the inventory sets one), so alerts, the log export and
  the audit evidence name the server rather than the provider's default
- Updates all packages
- Installs common tools (curl, git, fail2ban, etc.)
- Creates the `deploy` user and the `admin` break-glass user
- Copies your SSH public key into each account's `authorized_keys`
- Grants `deploy` passwordless sudo (default mode) and `admin` full sudo
- Creates the server's age key and prints its public half (also kept in
  `/etc/vps-scaffold/age/key.pub`)

Bootstrap also starts fail2ban, which bans an address for an hour after five
failed sign-ins within ten minutes, and counts failures from the ten minutes
before it started. Before bootstrap the `deploy` account does not exist, so
every sign-in attempted as `deploy` is a failure. `provision.sh` and
`restore.sh` therefore sign in as `deploy` at most once before bootstrap, and
a dry run not at all. If you are refused at sign-in after bootstrap, wait an
hour, or unban your address from the provider's console with
`sudo fail2ban-client set sshd unbanip <your public address>`.

## Step 5 — Verify deploy user access

Before locking down SSH, confirm you can connect as the account the plays
use. In restricted mode that is `admin`, because the deploy account has no
sudo beyond `vps-deploy`; otherwise it is the deploy user:

```bash
ssh deploy@YOUR_SERVER_IP
# or, if you set up ~/.ssh/config:
ssh myserver
```

You should get a shell prompt. Test that sudo works:

```bash
sudo whoami
# should output: root
```

If this works, exit and continue. **Do not proceed to step 6 if this fails**
— you'll lock yourself out.

```bash
exit
```

## Step 6 — Run the first-run site playbook

Before this step, do the first two parts of Step 8: put the re-key commit on
`main`, and register the read-only deploy key that bootstrap made. This step
copies the deploy key to root's configuration and refuses to run without it.

This applies SSH hardening, OS hardening, installs Docker, configures the
firewall, and enables the slower first-run/compliance tasks.

```bash
ansible-playbook -i ansible/hosts scaffold/ansible/prepare-first-run.yml
ssh myserver-admin 'sudo vps-host-apply --first-run'
ssh myserver-admin 'sudo vps-host-apply --follow'
```

The first command prepares the server. The second starts the play on the
server, which goes on when you disconnect, and the third shows its progress
([12-applying-scaffold-updates.md](12-applying-scaffold-updates.md), "The
first site play"). A server that does not verify commit signatures, or whose
inventory is not in its repository, needs the play run from your computer:

```bash
ansible-playbook -i ansible/hosts scaffold/ansible/site-first-run.yml -e trim_apply=true
```

The first play removes the packages a new server does not need (docs/08,
"Least functionality: the trim"; `trim_apply=true`). Later plays follow the inventory's
`trim_apply`, which defaults to a weekly report only.

Use the quick path for routine updates later:

```bash
ansible-playbook -i ansible/hosts scaffold/ansible/site-quick.yml
```

**What this does:**
- Hardens SSH (disables root login, password auth, restricts to deploy and admin)
- Applies OS-level kernel hardening (dev-sec.io)
- Installs Docker CE and the compose plugin
- Adds `deploy` to the `docker` group (default mode)
- Configures UFW: allow 22, 80, 443 (TCP); 443 (UDP for HTTP/3)

## Step 7 — Verify the result

```bash
# SSH still works
ssh myserver

# Root login is now blocked:
ssh root@YOUR_SERVER_IP  # should be refused

# Docker is installed
docker --version
docker compose version

# Firewall is active
sudo ufw status
```

## Re-running and updating

The quick site playbook is safe to re-run at any time. Changes to roles or
variables will be applied on the next run:

```bash
ansible-playbook -i ansible/hosts scaffold/ansible/site-quick.yml
```

To re-run the heavier first-run/compliance pass:

```bash
ansible-playbook -i ansible/hosts scaffold/ansible/site-first-run.yml
```

To apply only specific roles:

```bash
# Only Docker-related tasks
ansible-playbook -i ansible/hosts scaffold/ansible/site-quick.yml --tags docker

# Only hardening tasks
ansible-playbook -i ansible/hosts scaffold/ansible/site-quick.yml --tags hardening
```

## Step 8 — Encrypt the secrets to the server, make the deploy key, then deploy

The first two parts of this step come before the first site play (Step 6).
The server keeps its secrets in SOPS ([13-secrets.md](13-secrets.md)): the
box renders its own `.env` files from `secrets/` at every deploy, so nothing
is copied to it. Bootstrap (Step 4) created the server's age key. Put its
public half on every rule in `.sops.yaml` except the recovery rule (the
general secrets rule, and the `secrets/host/` rule where the repo has one),
beside the owner and recovery keys. Then re-encrypt every file under
`secrets/` except `recovery.sops` and commit signed. sops cannot tell a
file's type from the `.sops` extension, so each call names it: env files are
`dotenv`, and any other file is a whole file of type `binary`.

```bash
ssh myserver 'sudo cat /etc/vps-scaffold/age/key.pub'
$EDITOR .sops.yaml
find secrets -name '*.sops' ! -name recovery.sops | while read -r f; do
  case "$f" in *.env.sops) t=dotenv ;; *) t=binary ;; esac
  sops updatekeys -y --input-type "$t" "$f"
done
git add .sops.yaml secrets && git commit -m "secrets: encrypt to the server's key"
git push origin HEAD:main
```

The first deploy needs at least `secrets/.env.sops` with `DOMAIN`
(`printf '%s' example.org | bash scripts/set-app-secret.sh --root DOMAIN`).
Do not edit `.env` on the box: the next deploy overwrites it.

Root fetches the private server repo with a read-only deploy key. Bootstrap
makes the key on the box at `/home/deploy/.ssh/github-deploy`
(`deploy_release_key_source`), and Step 6 copies it to
`/etc/vps-scaffold/deploy-key`. Register the key on the repository, then
confirm that GitHub holds it as read-only. In restricted mode, run the first
command as the admin alias with `sudo -u deploy` in front of the command on
the box.

```bash
ssh myserver 'cat ~/.ssh/github-deploy.pub' | gh repo deploy-key add - --repo yourorg/server-myserver --title "myserver read-only"
gh api repos/yourorg/server-myserver/keys --jq '.[] | [.title, .read_only] | @tsv'
```

Without `gh`, add the key under the repository's **Settings, Deploy keys**
and leave "Allow write access" unticked.

Once the site play (Step 6) has run, the first deploy fetches `main`,
verifies it, exports the release, renders `secrets/` and brings the stack up.
Nothing is cloned onto the box:

```bash
ssh myserver 'sudo vps-deploy'
```

## Step 9 — Backups and off-host logs

Both need an AWS account with an administrator profile on this computer
(`aws configure --profile <name>`). `new-server` asks for the region. The
scripts below use Sydney, `ap-southeast-2`, unless you give another with
`--region`. The AWS resources are created from your computer:

```bash
pip install boto3
# Backup bucket + scoped IAM user; the key goes into secrets/backup/config.env.sops
python3 scripts/aws-backup-setup.py --profile my-aws-admin --bucket myserver-backups --iam-user myserver-backup
# Object-locked log bucket + WRITE-ONLY IAM user; the key goes into ansible/hosts
python3 scripts/aws-logs-setup.py --profile my-aws-admin --bucket myserver-logs --iam-user myserver-log-writer
```

Each script checks that the bucket belongs to your account before it writes
any setting or key.

Neither script prints a secret. The backup key is written straight into the
encrypted restic settings, and the log-export key into the inventory, which
is then sealed into `secrets/recovery.sops`. Each database has its own
restic repository and password in `secrets/backup/services/<name>.env.sops`;
generate the password without seeing it:

```bash
openssl rand -base64 33 | bash scripts/set-app-secret.sh --backup <name> RESTIC_PASSWORD
```

Commit `secrets/` signed and push; the deploy installs the set into
`/etc/restic`. The site play installs restic, the backup scripts and the
units on any server whose repo carries `secrets/backup/config.env.sops`, so
run it and then deploy:

```bash
ansible-playbook -i ansible/hosts scaffold/ansible/site-quick.yml
ssh myserver ./deploy
```

A server without off-host logs sets `log_export_accept_none=true`. The
compliance pack must then record the gap, because the logs on the box are the
only record of what happened on it.

## Step 10 — Alerting and availability

The bundled ntfy server receives the box's alerts. `bash scripts/setup.sh
ntfy-password` runs before the provision and generates, without showing them,
ntfy's admin password, a bcrypt hash of it and the alert token. ntfy refuses a
declared token for a user made with its CLI, so `secrets/apps/ntfy/.env.sops`
holds the admin user as `NTFY_AUTH_USERS` and the token as `NTFY_AUTH_TOKENS`,
and the token is also stored as `notify_ntfy_token` in
`secrets/host/vars.env.sops`. `provision.sh` copies it onto the inventory's
host line, beside `notify_ntfy_url=http://127.0.0.1:8080/alerts`, before the
first site play, so that play writes it into the box's `notify.env` and no
second play is needed. Stage 9 only confirms that `notify.env` carries the
token and that ntfy accepts it; if `notify.env` lacks it, stage 9 runs the
`notify` role alone. `provision.sh` stops at its preflight while any of the
three values is missing.

Every other alert comes from the box, so a dead box is silent without a
dead-man's switch: a heartbeat the box sends every five minutes to a monitor
elsewhere, which alarms when the heartbeats stop. The recommended monitor is
a CloudWatch alarm in the organisation's AWS account, which posts to an
ntfy.sh topic through SNS. It costs nothing inside AWS's free tier, and it
does not depend on the server's own ntfy.

`provision.sh` makes the heartbeat in its AWS stage, in the same `aws login`
session as the backups, so a new server needs nothing more from you than the
sign-in. For a server that is already running without it, run this once from
the server repo after `aws login`:

```bash
python3 scripts/heartbeat-setup.py enable
python3 scripts/heartbeat-setup.py qr
```

`enable` makes a new ntfy.sh topic and keeps its address in
`secrets/recovery.sops` as `HEARTBEAT_NTFY_URL`. It then deploys
`cloudformation/heartbeat.yaml` (an IAM user that can put the heartbeat
metric and nothing else, the SNS topic and the alarm), writes the user's
access key into `secrets/host/vars.env.sops` without showing it, confirms
the ntfy.sh subscription, and sends a test alarm that must reach the topic
before it goes further. The result is recorded in
`commissioning/evidence/heartbeat.json`. It then sets
`notify_heartbeat_cloudwatch: true` in `ansible/inventory.yml` and makes one
commit of the files it changed. Push that commit, and the server applies the
setting by itself. A second run changes nothing and sends no test alarm.
The server's name is read from the inventory (`notify_heartbeat_server`, when
the stack was made under another name); `--server NAME` overrides it.

`qr` shows the topic as a QR code: each person who should be paged when the
server is down scans it in the ntfy app. The address is the only key to the
topic, so keep it in the vault and nowhere else. The alarm stays raised until
the first heartbeat arrives, and a recovery message then follows.

An estate that already runs its own monitor, such as a self-hosted Gatus or
Uptime Kuma, can set its ping URL as `notify_deadman_url` instead
(`roles/notify/defaults/main.yml` gives the forms). That monitor must alert
by email or phone, never through this server's ntfy, and it must stay up
when this server's network does not: a monitor on a home or office line
pages a false outage whenever that line drops, and the smoke test warns
when the URL is an IP address.

## Step 11 — Auth tier (if any app needs a login wall)

Uncomment the `apps/auth` include, write the gateway's settings into
`secrets/apps/auth/.env.sops` with `set-app-secret.sh` (keep
`TOTP_ENABLED=true` — admins get email-OTP **plus** TOTP), and guard routes
by app role with `import role "<app>" "<role>" <upstream>`. See
[07-auth.md](07-auth.md).

The gateway sends sign-in codes by email, and nobody, the first
administrator included, can sign in without it. With Amazon SES,
`scripts/aws-ses-setup.py` verifies the domain, makes SMTP credentials and
writes the email settings into the gateway's encrypted settings without
showing them. It reads the ntfy token for bounce alerts from stdin, never
from the command line:

```bash
sops --decrypt --input-type dotenv --output-type dotenv secrets/host/vars.env.sops | sed -n 's/^notify_ntfy_token=//p' \
  | python3 scripts/aws-ses-setup.py --profile my-aws-admin --domain example.org \
      --ntfy-url https://ntfy.example.org/alerts --ntfy-token-stdin
```

The bounce alerts are posted from AWS, so `--ntfy-url` must be reachable from
the internet (ntfy with `ntfy.caddy` enabled, or a hosted ntfy topic). Add
the DNS records the script prints. A new SES account sends only to verified
addresses (the "sandbox"); the script reports whether the account has
production access, and if it has not, request it in the SES console under
**Account dashboard, Request production access** before anyone else needs to
sign in.

## Step 12 — Recovery set (after any secret change)

The box is not "set-and-forget" until a total loss is survivable. Everything
NOT in git in plain form — `ansible/hosts`, the server `.env`, every
`apps/*/.env`, and the restic **repository password** (without which the
offsite backups are undecryptable) — must survive the box.

On a server that keeps its secrets in SOPS ([13-secrets.md](13-secrets.md))
this step is a check, not a task: the env files are under `secrets/`, the
restic configuration under `secrets/backup/`, and the inventory in
`secrets/recovery.sops`, so the repository and the recovery key in the
password manager are the recovery set. Keep the inventory's copy current
with `bash scripts/setup.sh seal-inventory` after any change to
`ansible/hosts` (`provision.sh` does it at the end of a run), confirm the
recovery key is stored where it should be, and check that
`scripts/post-provision-smoke-test.sh` reports the set as held in SOPS.
The encrypted recovery bundle of earlier releases is retired (2026-12-06).
The full rebuild drill and RTO log are in [09-recovery.md](09-recovery.md).

## Step 13 — Evidence baseline

```bash
# Mode-aware end-to-end smoke test. --strict also fails on a missing/stale
# recovery set (Step 12) or an unconfigured alerting/log-export layer:
bash scripts/post-provision-smoke-test.sh myserver --require-backup --strict
# Full audit bundle (OpenSCAP L1+L2, docker-bench, compose audit, Trivy,
# Lynis, host captures with a control-tagged INDEX):
ansible-playbook -i ansible/hosts scaffold/ansible/audit-all.yml
# Fire the timers once, eyeball their output:
ssh myserver 'sudo systemctl start vuln-scan.service restore-drill.service log-export.service'
```

The smoke test reads the box, not the repository. Its "Auth" section applies
when `docker-compose.yml` includes `apps/auth/docker-compose.yml`: it finds
the running gateway container and reads `TOTP_ENABLED` from that container's
environment through `docker inspect`, so a second step for administrators
that is set in the repo but not deployed is reported as a failure
([07-auth.md](07-auth.md), "Admin two-factor"). No other value from the
container's environment is printed. On a server without the gateway the
section is a warning that the check does not apply.

Give the reviewer the server's completed `compliance/` records and the
`reports/` bundle. See the [Victorian health plan](compliance-plan-vic-health.md)
for deployments that use it.

## Step 14 — Restricted access mode

A new server is already in restricted mode, so a server provisioned from the
current inventory has nothing to do in this step. A server built before
2026-12-08 that still declares `unrestricted-deploy` follows the runbook in
[05-access-model.md](05-access-model.md): the `admin` break-glass account
exists from bootstrap, so verify `ssh admin@host 'sudo -n true && sudo docker ps'`
once the box serves, then remove the exception and the setting it permits and
switch `ansible_user=admin`.

From then on the deploy account can run only `./deploy`. Everything above
that used `sudo` or `docker compose` through the deploy alias is run through
the admin alias instead: the smoke test (pass the admin alias, so it detects
the mode from the account it connects as), the timers and the ntfy token.
The site plays run as `admin`
from the inventory.

## Upgrading an existing instance

Renovate bumps the `scaffold` pointer in the server repo and the automatic
deploy ships the compose and Caddy parts; the host layer (roles, timers,
scripts) changes on a site play, which a release-tree server runs itself
each night unless an upgrade note needs a person; the "Host play due" alert
says when a person is needed. The runbook is
[12-applying-scaffold-updates.md](12-applying-scaffold-updates.md); the
**per-change operator actions** live in the upgrade notes,
[../upgrading.d/](../upgrading.d/), one file per change, and
[../UPGRADING.md](../UPGRADING.md) says how to read them. Read every note
newer than your current pointer before re-running the site play.

---

Next: [04-server-repo.md](04-server-repo.md)
