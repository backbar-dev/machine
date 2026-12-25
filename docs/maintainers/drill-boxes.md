# Drill boxes

Drill boxes are disposable cloud servers for developing Backbar itself. Each
drill makes a fresh Ubuntu 24.04 server from the provider's blank image,
builds it from nothing with this scaffold, runs its checks, and deletes it.
No box lives long enough to drift or need patching, so every drill is a
rebuild from a clean start.

This is maintainer tooling. People building apps with Backbar, and
organisations running it, do not need it. Nothing in setup, provisioning or
the app template asks for a cloud token, and commissioning a server stays the
same on any provider.

The tool is `scripts/drillbox/drillbox`, with its Go source in `scripts/drillbox/tool`. Hetzner Cloud is its only provider so far.

## The one-off setup

The owner does these steps once. They were done on 2026-12-07.

1. Open a Hetzner Cloud account at console.hetzner.com.
2. Create a project named `backbar-drills`. Hetzner issues API tokens per
   project, so a token from this project can reach nothing else in the
   account.
3. In that project, open Security, then API tokens, and generate a token
   with Read & Write permission. Hetzner shows the token only once.
4. From the root of this repository, run:

   ```bash
   scripts/drillbox/drillbox store-token
   ```

   Paste the token at the hidden prompt. The tool checks it with one
   read-only call, which lists the project's servers, and then saves it to
   `~/.config/backbar/hcloud-token` with mode 0600. If Hetzner refuses the
   token, nothing is saved. To keep the token encrypted with SOPS instead,
   add `--sops <age recipient>`, which saves it to
   `~/.config/backbar/hcloud-token.sops.json`. A token can also be piped in
   from a password manager, for example
   `op read op://Private/hcloud/token | scripts/drillbox/drillbox store-token`.

The token is never a command-line argument and is never printed. The tool
reads it from `HCLOUD_TOKEN`, from the 0600 file (and refuses a file that
anyone else can read), or from the SOPS file, and sends it only to
`api.hetzner.cloud`.

5. Install the reaper on the fleet runner, as "The reaper" below describes.

## Running a drill

```bash
make drill-rebuild                          # every stage, then delete the box
scripts/drillbox/drill-rebuild.sh --stages provision,witness,audit-live
scripts/drillbox/drill-rebuild.sh --list-stages
```

The drill programme is a sequence of named stages. A run can take any of
them, and each one ends as pass, fail or skip in the report, with its reason.

| Step | Stage | What it shows |
| ---: | --- | --- |
| 1 | `provision` | A fresh box passes image verification, bootstrap, the first site play and a reboot. |
| 2 | `witness` | From outside the box, admin signs in with the run's key, root and passwords are refused, only SSH answers, and systemd has no failed unit. |
| 3 | `audit-live` | The live-state checks pass. |
| 3 | `audit-smoke` | The smoke test's results are recorded. A drill box has no stack deployed, so its stack checks fail, and this stage never fails the drill. |
| 3 | `audit-cis` | The pinned OpenSCAP scan matches `ansible/cis/expected-results.tsv`. |
| 3 | `containment` | Every probe of the containment suite is denied. |
| 4 | `txn-change` | A change to access reverts itself (the access guard, docs/12). Nine scenarios: a normal play applies and the guard disarms; a bad `sshd_config`, the firewall rule that allows port 22 removed and an emptied `authorized_keys` are each refused from outside while held, then reverted, and a fresh sign in works; an apply killed part-way is restored by the timer; a reboot while armed is restored before SSH starts; a sudoers tightening is kept though Caddy stops answering (only access checks revert); admin's sudo breaking restores admin's grant and leaves a deploy tightening alone; an inventory-only change of the admin key applies under the guard, the old key stops working, the new one signs in, and the rotation is kept though Caddy stops answering. |
| 5 | `interrupted-deploy` | A deploy cut off part-way recovers by itself. This stage skips until #295 and #296 merge. |
| 6 | `blue-green` | Blue/green deploys drop no request. This stage skips until #295 merges. |
| 7 | `userns-remap` | userns-remap works on a clean install. This stage skips until #315 merges. |
| 8 | `restore` | The whole install is destroyed and restored from backup. This stage skips until a throwaway backup target is built. |
| 9 | `revoked-credentials` | A restored gateway does not revive revoked credentials. This stage skips until the gateway's fix lands. |
| 10 | `soak` | The box is left alone for some days and then measured. |

A run that makes its own box deletes it on exit, whatever happened, unless
`--keep` is given. The results go to `reports/drill-rebuild-<time>/`, with
`report.json`, `report.md` and each stage's log. The data in every stage is
synthetic, and each credential is made for the run and thrown away: the run's
SSH key, the deploy key, the containment suite's secrets and the throwaway
inventory.

The provision stage leaves `vps_drill_box` unset, because the throwaway
inventory names no production endpoint at all, and because the drill marker
blocks container egress, which would let the containment suite's egress
probes pass for the wrong reason. `--drill-marker` sets it when a drill needs
it.

A soak starts with `--soak-days N` (1 to 13). The first run records the start
on the box and leaves the box running; a later run measures it:

```bash
scripts/drillbox/drill-rebuild.sh --soak-days 7 --stages provision,soak
scripts/drillbox/drill-rebuild.sh --box reports/drill-rebuild-<time>/box.json --stages soak
```

The containment suite and the security lab can each run on a drill box by
themselves:

```bash
make containment-drillbox
scripts/security-lab/lab.sh up --drillbox lab1      # then status, smoke, down
```

The security lab on a drill box listens on the box's 127.0.0.1 only, and
`lab.sh` prints the SSH tunnel that brings the port to this computer.

### A dry run without a cloud account

`scripts/drillbox/lima-box.sh` makes a Lima VM that stands in for a drill
box, so that every stage after `up` can be tried on this computer:

```bash
scripts/drillbox/lima-box.sh up dry1
scripts/drillbox/drill-rebuild.sh --box ~/.local/state/backbar/drillbox/lima-dry1/box.json
scripts/drillbox/lima-box.sh down dry1
```

### The first run test

`scripts/drillbox/first-run-test.sh` has a new virtual server with 1 GB of
memory run its own first site play (docs/12, "The first site play"). One
preparation is killed before sshd restarts, and the next must leave a running
sshd that refuses root. One attempt fails and is retried, and whatever follows
the play is killed part-way.
The First run test workflow runs it on a pull request that changes the parts of
the first run, and keeps the times and the memory record with its logs. The
runner is close to the virtual server, so the test does not show the time that
a distant server saves.

### The upgrade test

`scripts/drillbox/upgrade-test.sh` builds a box with the last release and has it
upgrade itself to a later commit. The Release workflow runs it on a KVM virtual
machine (`scripts/drillbox/qemu-box.sh`) before it publishes a release. To run
the test by hand, give it a fresh box and two commits that have been pushed to
Machine:

```bash
scripts/drillbox/lima-box.sh up upgrade
scripts/drillbox/upgrade-test.sh ~/.local/state/backbar/drillbox/lima-upgrade/box.json v2026.12.21.5 v2026.12.21.6 /tmp/upgrade-test
scripts/drillbox/lima-box.sh down upgrade
```

docs/12, "Changes to the deploy boundary", says what a pass does and does not
show. A pull request that removes an access or conformance check on purpose names
it in `RETIRED` in `upgrade-test.sh`, and the next pull request empties the list.

#### When no release can pass

Every release is tested from the last one, so a fault in the last release can
block its own fix. The alert "A Machine release is blocked" says which side
probably failed, unless the run ended too early to tell. If the run stopped on
something passing, such as a download or GitHub's request limit, run the failed
CI again on the head of `main` first.

**The deploy engine was not published.** The log of the job "Publish vps-deployd"
gives the reason. If the job was cancelled or lost its connection, run it again. If
the release `deployd-v<version>` has stayed a draft, check that no other run of the
Release workflow is publishing it, delete the draft and run the job again. If the
version was published with other bytes, leave the published release as it is,
because servers may have installed it: raise `deployd/VERSION` in a pull request,
and run `bash deployd/build.sh --write` in the same change.

**Nothing has been released for 90 days.** This needs nothing from you. GitHub
has then deleted the record that shows how the last release was published, and
the test accepts that answer about a release of that age. A server that has yet
to apply such a release asks a person.

**The last release can no longer be built.** A download it needs may have gone.
In one pull request, change the `last=` line in
`.github/workflows/upgrade-test.yml` to name the newest release that can still be
built, and say why beside it. Put the line back once a release has been
published.

**The last release's own updater is faulty.** Test from the release before it in
the same way. The servers that already run the faulty release cannot apply the
fix by themselves, so its upgrade note says `Auto-apply: no` and gives the
command to run on each: `sudo vps-host-apply --notes-done` if that still works,
and the site play from a laptop if it does not (docs/12, "Running the play by
hand").

**No earlier release can be built either.** The fix then has to be published
without the test, which is the owner's decision. The pull request removes the
test from `release.yml` along with the assertions in `test_release_selection.py`
and `test_machine_release.py` that hold it there, and its upgrade note says
`Auto-apply: no`, so that a person looks at each server. The next pull request puts both back.

A release made by hand is not a way round this. Servers accept only a release
that the Release workflow on `main` published. They look for the names of
`release.yml`, its `Tag a release` job and its `Create the release` step, so
none of these may be renamed.

## Running tests on a box

Full test suites run on a disposable box and not on the laptop. A suite that
builds a large Go cache or pulls Docker images grows the laptop's disk without
limit, and several agents running suites together compete for its processor.
`drillbox test` makes a box, sends the working tree, runs one command there and
deletes the box:

```bash
scripts/drillbox/drillbox test REPO [--ref REF] [--max-minutes 60] -- COMMAND...
scripts/drillbox/drillbox test . -- bash scripts/drillbox/molecule-on-box.sh default
scripts/drillbox/drillbox test ~/code/vps-scaffold-auth -- go test ./...
scripts/drillbox/drillbox sweep [--dry-run]
```

- The box is a `cpx22` (2 vCPU, 4 GB, about US$0.035 an hour in Helsinki, so US$0.04
  for a run of up to an hour), the cheapest allowed type with the memory Molecule
  needs. `--type` and `--location` take any other allowed value. A suite that the
  kernel kills for memory on 4 GB (Interlock's `internal/server` tests do) needs `--type cpx32`
  (4 vCPU, 8 GB, about US$0.07 an hour).
- It installs only what the repository needs: Docker for Molecule, compose and
  `docker/` directories, Go when there is a `go.mod`, Node.js when there are JavaScript files, and a Python virtual
  environment (`/opt/venv`) when there is a `requirements.txt`. `--need docker,go,python`
  chooses by hand.
- It sends the working tree: tracked and untracked files, uncommitted changes
  included, minus whatever `.gitignore` ignores. `--ref` sends a commit instead.
  A `.git` directory is made on the box from what was sent.
- It never sends a secret. `.env` files, `*.sops` files, `secrets/` directories,
  SSH, cloud and GnuPG directories, key and credential files, a file that begins
  with a private-key header, and a symlink that points outside the repository stay
  behind, and each is named on the screen. A repository lists the throwaway test
  keys its tests need, as exact paths, in `.drillbox-allow` (Machine's lists
  the Molecule fixtures).
- The command runs as root in `/root/work`, with Go and the virtual environment on
  the path and `DRILLBOX_RESULTS` set to a directory whose contents come back. The
  output streams to the screen and to `output.log`. The exit status is the command's.
  Results go to `~/.local/state/backbar/drillbox-results/RUN/` (or `--results`).
- The box is deleted on success, failure, Ctrl-C, a dropped connection and a
  timeout. Its lifetime is `--max-minutes` (default 60, at most 720), and that is also
  its expiry label, so the hourly reaper deletes it if the laptop is shut mid-run. The
  command itself is stopped four minutes before the cap. The cost is printed from the
  spend ledger, and counts against the monthly budget like any drill box.
- Test boxes are drill boxes whose run name starts with `t-`, so `drillbox list`
  shows them. `drillbox sweep` deletes the test boxes that have passed their expiry,
  and every `drillbox test` starts by running it. `drillbox reap` deletes them too.

## The performance baseline

At each release tag a maintainer records a short performance baseline. It is a
documented command and not a workflow, because it needs the Hetzner token that
lives on the maintainer's computer (and the releases themselves are cut by
`release.yml`, which holds no cloud credentials). It reuses the waterfall in
`bench/waterfall/`: two drill boxes, a `cpx12` as the server under test and a
`cpx22` as the load generator, both deleted when it finishes.

```bash
GATEWAY=~/path/to/vps-scaffold-auth TEMPLATE=~/path/to/vps-app-template \
  bench/waterfall/baseline.sh --tag v2026.12.08.15
```

The run measures five stages three times each, in interleaved rounds so that
drift in the shared host reaches every stage alike: a native Go server, Caddy
with TLS, the production preamble (headers, compression and the JSON access
log), forward_auth with Interlock signing Ed25519, and a Circuit page. For each
stage it records CPU a request for every process. It takes about 25 minutes
(40 at most, after which it stops itself) and costs under US$0.10, because both
boxes are billed for one hour; the boxes' lifetime is one hour, so the reaper
deletes them even if the run is cut off.

It writes `bench/waterfall/results-<date>.json` in the checkout (schema
`backbar.perf-waterfall/1`, with `-2` added for a second release on the same
day) and compares it with the latest earlier results file. Throughput is
compared as a share of the native Go control, measured in the same rounds, so
that a slower or faster box does not look like a regression. A change counts
only when it is larger than the run-to-run spread: the largest spread among
the runs compared, and never less than 10%. CPU a request is compared the same
way. A regression is reported and never blocks anything: `baseline.sh` posts it
to the ntfy topic named in `BASELINE_NTFY_URL` and adds one line to the
release's notes with `gh release edit`. Commit the results file on a branch and
open a pull request so that the next release has something to compare with.
`--no-publish` skips the ntfy message and the release note.

## The limits

drillbox touches only servers and SSH keys labelled `backbar-drill=1`. Every
list asks Hetzner for that label, and every delete checks the label again on
the resource itself, so a mistake in a query still cannot reach any other
server. The tests check this against a mock that ignores the label filter.

| Limit | Value |
| --- | --- |
| Drill servers at once | 3, which `--max-servers` can lower, or raise to 5 at most |
| Lifetime (TTL) | 12 hours at most; 14 days at most for a soak box (`--soak`) |
| Server types | The small types `cpx12`, `cpx22`, `cpx32` (for test suites that need 8 GB), `cx23`, `cax11` and `cpx11`, each only where Hetzner offers it at the time |
| Locations | `hel1`, `nbg1`, `fsn1`, `ash` and `hil` |

The default is a `cpx12` in Helsinki (`hel1`), which has one vCPU and 2 GB,
like the smallest production server. In December 2026 Hetzner had deprecated
`cx22` and `cpx11` in Europe and had sold out of `cx23` and `cax11`, so
`drillbox up` asks Hetzner what is offered before it creates anything.

## The spend ledger

Hetzner has no spending cap, so drillbox keeps its own books and enforces a
monthly budget of US$10. The budget is `DRILLBOX_BUDGET_USD` in
`scripts/drillbox/budget.conf`. The wrapper reads it from that file and from
nowhere else: no option and no environment variable changes it, so raising it
is a change to the repository.

The ledger is `~/.local/state/backbar/drillbox/ledger.jsonl`, an append-only
file with one JSON line for each event. `up` writes a line with the box's name,
type, location and start, and `down` and `reap` write the end. A reconcile
reads the live server list and mends the ledger: it adopts a live box the
ledger has not recorded, and ends a box that has gone. `up`, `down`, `reap`
and `spend` each reconcile first. A box that vanished at or after its expiry,
because the reaper on another machine (the homelab) deleted it, ends at its
`expires` label or when last seen live, whichever is later. A box that vanished
before its expiry ends when last seen live.

A box costs its hourly price for each started hour, from creation to deletion.
The hourly price is the server type plus its primary IPv4 address in that
location, taken from Hetzner's pricing API with the same token, and cached for
the UTC day in `prices.json` in the state directory. Prices in euros are
converted at a pinned rate, rounded up. If the API fails, drillbox uses the
pinned table in `scripts/drillbox/tool/spend.go`, which also rounds up. A month
is a calendar month in UTC, and each billed hour belongs to the month it begins
in.

When `up` runs it works out the month's committed spend, which is what has been
billed plus what each running box will cost if it runs to its expiry. It adds
the worst case for the new box, which is its price times its TTL in whole
hours. It refuses, before creating anything, if the total would pass the
budget. It warns when the total reaches 80% of the budget. For a soak, it
prints the projected cost before it creates the box.

```bash
scripts/drillbox/drillbox spend           # the month's total, each box, and what is left
scripts/drillbox/drillbox spend --json
```

The ledger covers what drillbox knows. A box made by hand in the Hetzner
console without the `backbar-drill=1` label is not in it, and neither is
anything else in the project, so the Hetzner invoice is still the final word.
The reaper on the homelab runs an older drillbox that writes no ledger, and
that is fine: the next reconcile on the laptop ends those boxes at their
expiry.

## The reaper

Four things stand between a forgotten drill box and an open-ended bill.

1. Every drill script runs `drillbox down` from an EXIT trap, so the box is
   deleted when the script ends, fails or is interrupted.
2. The fleet's self-hosted runner runs `drillbox reap` every hour. This is
   the reaper's main home, because the runner does not sleep. The owner
   installs it once, in the private repository whose workflows the runner
   serves: copy `scripts/drillbox/fleet-reap.yml` to that repository's
   `.github/workflows/drillbox-reap.yml`, add the runner's own label to
   `runs-on`, and add the drill project's token as the repository secret
   `HCLOUD_DRILL_TOKEN`. The workflow must not go in this repository, which
   is public, because a self-hosted runner holding a token must never run
   workflows that a public repository's pull requests can start.
3. `scripts/drillbox/install-reaper.sh` installs the same hourly reap on a
   maintainer's laptop, as a launchd agent on macOS or a systemd user timer
   on Linux. This laptop timer runs only while the laptop is awake.
4. Each box powers itself off at its expiry, through a systemd timer that
   cloud-init installs at first boot (and a scheduled shutdown for the first
   boot). Hetzner still bills a stopped server until it is deleted, so the
   power-off stops the box doing anything but does not stop the cost.

`drillbox reap` deletes every drill server past its expiry, and every drill
server with no readable expiry. It also deletes drill SSH keys that no live
drill server uses. `drillbox reap --dry-run` says what it would delete, and
`drillbox list` shows the drill servers and when each one expires.

## What Hetzner does not do

Hetzner Cloud has no server expiry and no spending cap. Its cost alerts are
a convenience and do not stop spending; the spend ledger above is the cap. A server is billed by the hour,
rounded up, from creation until it is deleted, whether it is running or
stopped. A primary IPv4 address is billed separately. Each account has
resource limits, shown on the project's Limits tab and raised only by a
request to Hetzner; the default limit on projects is 20. The server limit on
a new account works as a natural ceiling behind the tool's own limit of
three. (Hetzner's billing and cloud FAQs, docs.hetzner.com, read on
2026-12-07.)

## Cost

Check Hetzner's current price before relying on these figures. In December
2026 a `cpx12` in Helsinki cost about US$0.019 an hour, and its IPv4 address
about US$0.001 an hour, both including GST. At those prices a three-hour
drill costs about six cents, and a 13-day soak, whose box lives 14 days, about seven dollars.
The first real run on 2026-12-07 made one box, signed in to it and deleted
it within two minutes, and was billed as one hour, about two cents.

## The yearly rebuild drill stays with a person

Drill boxes test the platform. The yearly rebuild drill restores a real
production server onto a fresh budget server from its recovery set and
backups (docs/09-recovery.md), and a person still runs it.

## Adding a provider

Everything after `drillbox up` needs only the box's address and SSH, so a
second cloud is one more adapter in `scripts/drillbox/tool`. An adapter implements
the `provider` interface in `provider.go`: upload, list and delete an SSH key;
create, read, list and delete a server; and validate a server type and
location. It must keep to three rules, which the Hetzner tests check: a list
returns only what carries every label asked for, deleting something already
gone succeeds, and validation refuses any type outside the adapter's
allow-list of small types. Register the adapter in `newProvider`, and select
it with `DRILLBOX_PROVIDER`.

Vultr and DigitalOcean both take cloud-init user data and an SSH key at
creation. Vultr has labels as tags on instances, and DigitalOcean has tags on
droplets and none on SSH keys, so a DigitalOcean adapter would match its keys
by name (`backbar-drill-<run>`) and treat a key without a live droplet as an
orphan. Each provider's token belongs in a project or team of its own, as
Hetzner's does.
