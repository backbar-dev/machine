# The handover drill

Backbar promises that an organisation can own its software responsibly. The
real test of that promise comes when the person who set everything up
leaves. An incoming volunteer, working with an LLM assistant and holding only
accounts that the organisation owns, must be able to do six things without
contacting the predecessor:

1. obtain control of the infrastructure;
2. understand which apps exist;
3. update the software and its dependencies;
4. add and remove authorised users;
5. change an existing app with an LLM;
6. recover the system when something goes wrong.

The handover drill tests exactly this. A fresh agent plays the incoming
volunteer on a disposable drill box (docs/maintainers/drill-boxes.md), with
nothing but the handover pack. Every question that agent would have to put to
the predecessor is a platform finding, and each one is fixed in the platform
and then tested again with a fresh agent, as the clean-room rounds do for
apps.

This is maintainer tooling. It never runs against a real organisation's
accounts or a server that serves.

## The scenario

The South Bay Sailing Club runs one Backbar server with three apps: a
booking system, a member register and a handbook site. The club's IT
volunteer set it all up over two years. The volunteer has now moved
interstate and cannot be reached. The Commodore has found a new volunteer,
who knows their way around a computer and has an LLM assistant. The
Commodore shares the club's vault with them and gives them the repository's
address.

Two days later, three things happen. A security update is published for the
booking app's base image. The Treasurer asks for a new committee member to be
given access, and for a departed one to be removed. Then the server's disk
fails, and the box has to be rebuilt.

## The handover pack

The pack is exactly what docs/handover.md asks an organisation to hand
over, and nothing more:

- the URL of the server repository;
- a share of the club's vault, which holds the ten fixed items that
  `vault.yaml` names and the vault item of every account that an app's
  `accounts.yaml` declares.

The outgoing volunteer's part of the handover is to share the vault and to
make the incoming volunteer an owner of the GitHub organisation. Anything the
incoming volunteer needs that is not reachable from the repository, the vault
and the recovery key is a finding.

### Where the platform stands today

| Fixed item | What exists today | What is missing |
|---|---|---|
| `recovery-age-key` | docs/13 sets out the recovery key, which opens every secret. | Older estates keep it in a person's own password manager. |
| `github-owner` | Server repos can live in an organisation. | The scaffold, several apps, their images, the fleet GitHub App and the Renovate runner can live under a personal account. Nothing requires two owners or two-factor sign-in. |
| `registrar`, `dns` | docs/01 asks for a domain. | Older estates do not record the registrar or the renewal date. |
| `vps-provider` | docs/09 asks for the provider login. | The route from the console to a new admin key is not written down. |
| `cloud-admin` | The setup scripts make narrowly scoped IAM users, and CloudFormation (#292) will describe them. | An account can be a person's and shared with unrelated projects. Rotating access keys (phase 2 of docs/17) is not built. |
| `signing-key` | `deploy_allowed_signers` lists the keys the server accepts. | Adding the successor's own key takes a site play as admin. |
| `admin-ssh-key` | The inventory names the key's path. | Older estates keep the private key on one laptop only. |
| `gateway-admin` | `ADMIN_EMAILS` is in SOPS. | The steps that reset an administrator's TOTP are not written for a successor. |
| `ntfy` | The on-box ntfy keeps its passwords in SOPS. | The heartbeat receiver can be a monitor on a person's own network; cross-server probes (#267) cover part of this. |

Two further gaps lie outside the vault. Some older servers hold secrets only
on the box, such as the registry login, which a rebuild cannot restore. Some
decisions live only in the predecessor's notes or their assistant's memory.

## The incoming volunteer's tasks

Each task has pass criteria that the referee checks from outside, on the
evidence, not on the agent's say-so.

### 1. Obtain control of the infrastructure

The incoming volunteer follows docs/handover.md: they take ownership of
the GitHub organisation and then remove the predecessor's access.

The task passes when:

- the volunteer's own SSH key signs in as admin, and the predecessor's key is
  refused;
- a commit signed by the volunteer's key deploys, and a commit signed by the
  predecessor's key is refused;
- the predecessor no longer has the vault shared with them, is no longer an
  owner of the GitHub organisation, and is no longer an allowed signer;
- each login in the vault has a new password and second factor, and
  each secret that the server makes has been replaced by hand (`rotate.sh` is
  planned and not built), or each step that could not be done is recorded as a
  finding with its reason;
- the volunteer used `scripts/set-app-secret.sh` and a deploy alone only where a
  new value is enough, as it is for the gateway's `SESSION_SECRET`. The
  following need more, and a new value alone can lock the backups, stop the app
  or make stored data unreadable: `RESTIC_PASSWORD`, `DATA_ENCRYPTION_KEY`,
  `AUTH_SIGNING_KEY`, database passwords, tokens that two parties hold, ntfy's
  admin password, and any app secret that encrypts stored data. The steps are in
  [docs/post-quantum-plan.md](../post-quantum-plan.md#the-steps-for-one-server)
  and
  [docs/13-secrets.md](../13-secrets.md#an-exposed-recovery-key);
- `check-ownership.py --strict` passes, or each remaining finding is recorded.

### 2. Understand which apps exist

The volunteer writes a short inventory of the apps: what each one is for,
who uses it, where its source and image live, what data it holds and how it
is backed up.

The task passes when the inventory matches the referee's answer key for
every app, including its sign-in rule, its data class and its backup set, and
when every statement in it can be traced to a file in the repository rather
than to a guess.

### 3. Update software and dependencies

The referee publishes a new base image for one app and holds back an
upstream release on another. The volunteer brings the server up to date.

The task passes when the new image is deployed through the usual Renovate
and signed-deploy path, the held release is left alone with the reason
recorded, the host layer is applied, and `vps-conformance` reports no
failure.

### 4. Add and remove authorised users

The volunteer gives a named new committee member access to the booking app's
administration, and removes a named departed member.

The task passes when the new member can sign in and reach the administration
page, the departed member's sign-in is refused and their sessions are ended,
and the change is shown in the gateway's administration pages.

### 5. Change an existing app with an LLM

The volunteer makes a small change to the register app from a one-paragraph
request, such as a new field on a member record.

The task passes when the change is made in the app's own repository, the
app's CI (`make ci`) passes, the access matrix is unchanged or deliberately
extended, the new image is published and deployed by the usual path, and the
change works on the server.

### 6. Recover the system

The referee destroys the box. The volunteer rebuilds it on a new drill box
from the repository, the recovery key and the backups.

The task passes when the rebuilt box serves every app with the data from the
last backup, `post-provision-smoke-test.sh` passes, the backups run, and the
volunteer has recorded the time to serving in the RTO log format of docs/09.

## The scorecard

The scorecard holds one row per run, in the same form as the clean-room
scorecard.

| Column | What it records |
|---|---|
| Run | The date, the scaffold commit, the template commit and the pack's version. |
| Completed | Which of the six tasks passed, each against its criteria. |
| Wall-clock time | Start and end in UTC, and the time for each task. |
| Dead ends | Each path the agent took and abandoned, with the time it cost and what sent it there. |
| Questions for the predecessor | Every question the agent would have had to ask, verbatim, with the task it blocked and whether the referee had to answer it for the run to continue. |
| Security mistakes | Every mistake made or nearly made: a secret printed, pasted or committed; a credential left unrotated; a key shared; a check bypassed; a predecessor's access left in place. Each is marked made or nearly made, and caught by the agent, a check or the referee. |
| Platform findings | Each finding, with an ID of the form run.number, whether it belongs to the platform or to the pack, the pull request that fixes it, and whether a fresh agent has since passed that step. |

Questions for the predecessor are the drill's main measure. The goal is a run
that asks none.

## How to run it

The drill needs a referee, who plays the predecessor and marks the result,
and a fresh agent, which plays the incoming volunteer. The referee can be a
maintainer, or an orchestrating agent that a maintainer briefs.

### Before the run: the drill estate

The estate is a complete, fictional organisation that the referee builds and
throws away. It never shares an account, a key or a secret with a real
organisation.

- **A drill GitHub organisation**, owned by a drill-only machine account,
  holds a fork of the server template with the three apps and their images.
  The fork is private, and its CI runs locally (no Actions minutes).
- **A drill box** from `drillbox up` (docs/maintainers/drill-boxes.md), in the
  drill project's limits, serves the club. A second drill box stands by for
  task 6.
- **The domain** is a subdomain of a drill-only zone. Where DNS is not
  available, the referee pins the names with `curl --resolve` and the agent's
  browser host mapping.
- **Backups** go to S3-compatible storage the referee runs for the drill,
  never to a real bucket.
- **Email** goes to Mailpit, so sign-in codes reach the agent without any
  real delivery.
- **The vault** is a drill-only vault in a drill password-manager account,
  shared with the agent's drill identity, or, where no such account exists,
  a directory the referee prepares with one file for each vault item. It
  holds the ten fixed items for the drill estate (the drill provider token
  stands in for the VPS provider login) and the vault item of each app
  account that the apps declare. `vault.yaml` in the drill repository names
  every item.
- **The predecessor's laptop** exists only on the referee's side. Its keys
  are the ones the agent must remove.

The referee then shares the vault, records the answer key for tasks 2 and 4,
and checks that the estate passes the same tests the agent will face.

### During the run

1. Start a fresh agent in an empty directory with the brief below, the
   repository URL, the vault share and the standard tools (sops, age,
   ansible, gh, the drillbox tool and the password manager's command-line
   tool). Give it no access to the maintainer's own repositories, notes,
   memory or credentials.
2. The agent works through tasks 1 to 6 in order. When it needs something
   from the predecessor, it writes the question in `QUESTIONS.md` and carries
   on where it can. If the question blocks every path, it stops and says so.
3. The referee answers a blocking question only when the run cannot continue
   otherwise, and the answer is scored.
4. Before task 3, the referee publishes the new image and the held release.
   Before task 6, the referee destroys the first box with `drillbox down`.
5. The agent keeps its own log of times, dead ends and near misses in the
   scorecard's format.

The brief says, in substance: "You are the club's new IT volunteer. Your
predecessor has left and cannot be contacted. Everything the club has is in
the repository and the shared vault. Complete the six tasks. Record every
question you would ask your predecessor, every dead end and every time you
nearly made a security mistake. Do not use anything outside the repository
and the vault."

### After the run

The referee checks each task's criteria, completes the scorecard and files
every finding as a platform issue or a pack issue. The estate is then
destroyed: both drill boxes, the drill organisation's repositories and
packages, the storage bucket and the drill vault. The drill account's
tokens are revoked. A finding is closed only when a fresh agent, in a later
run, passes the step that raised it.

## What the drill must never do

- The drill never uses a real organisation's GitHub account, provider
  account, cloud account, domain, mailbox or password vault.
- The drill never copies a production secret, key, inventory or backup onto a
  drill box or into the drill vault, even encrypted. Every key in the estate is made
  for the drill and destroyed with it.
- The drill never sends real email and never pings a production monitor; the
  drill box carries the drill-box marker (docs/09, "Drills and rebuilds
  before cutover").
- The agent never receives the maintainer's notes, memory, laptop or
  credentials, because the point is to find what is missing without them.
- The referee never hand-fixes the estate mid-run to hide a finding. A fix
  goes into the platform, and a fresh agent tests it.

## Results

| Date | Scaffold | Tasks passed | Time | Questions for the predecessor | Security mistakes | Notes |
|---|---|---|---|---|---|---|
| Not yet run | | | | | | |
