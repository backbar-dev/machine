# The independent reviewer: owner runbook

A change to a second-tier path (security, sign-in, deploy authority or a shared
interface) cannot merge until a reviewer that did not write it has run the
change and posted a passing check. This page sets up that reviewer once. After
it, nothing needs the owner except a pull request that fails three reviews.

The reviewer runs as one small service on a box you control, and nowhere else.
There is deliberately no GitHub Actions path. A workflow runs on a branch's own
copy, so anyone who can push a branch could change the workflow and post their
own passing check. The secrets therefore live only on the runner box, where no
pull-request code runs.

## What you do, in order

1. Create the App (one click).
2. Install the App on the repositories.
3. Run `claude setup-token` and give the token and the App key to the runner box.
4. Wait for the coordinator to switch the required check on (the last section).

The coordinator builds and starts the service itself, as a Machine service on
the demo instance. Nothing in this page deploys anything.

## 1. Create the App (one click)

On your own computer, in a copy of Machine, run:

```
python3 review/create-app
```

Open the address it prints. Press the button, then press "Create GitHub App" on
GitHub's own page. The script collects the App's ID and private key, writes the
key to `backbar-reviewer.pem` (readable by you alone) and prints the App ID. To
create the App under an organisation instead of your own account, add
`--org NAME`.

The App asks for four permissions only: checks (write), pull requests (read),
contents (read) and metadata (read). It cannot push, comment, approve or merge,
and it listens for no events.

## 2. Install the App on the repositories

On the App's page, choose "Install App", pick your account, choose "Only select
repositories", and select each repository that should have review. The first
three are `backbar-dev/machine`, `backbar-dev/interlock` and `backbar-dev/circuit`. Private
repositories need no other setup: the same service reviews them.

## 3. Give the runner box the token and the key

Run `claude setup-token` once. It prints a long token that begins `sk-ant-oat`
and belongs to your subscription. It is the only credential the model ever
sees, and it is never an API key. The runner refuses to start if
`ANTHROPIC_API_KEY` is set anywhere in its environment, so nothing can bill the
API by accident.

On the runner box, as a user that can use `sudo`, run these three commands. The
first two store the key and make the folder. The third asks for the token
without echoing it, and writes the settings file that only the service user can
read. Replace `THE_APP_ID` and `THE_MACHINE_COMMIT` with the App's ID and the
Machine commit the coordinator names.

```
sudo install -d -m 0750 -o reviewer -g reviewer /etc/backbar-review
sudo install -m 0600 -o reviewer -g reviewer backbar-reviewer.pem /etc/backbar-review/app.pem
read -rsp "Token: " T; echo; printf 'CLAUDE_CODE_OAUTH_TOKEN=%s\nREVIEW_APP_ID=THE_APP_ID\nREVIEW_APP_PRIVATE_KEY_FILE=/etc/backbar-review/app.pem\nREVIEW_MACHINE_SHA=THE_MACHINE_COMMIT\n' "$T" | sudo install -m 0600 -o reviewer -g reviewer /dev/stdin /etc/backbar-review/env; unset T
```

Then delete `backbar-reviewer.pem` from your own computer. The token lasts a
year. When it expires, run `claude setup-token` again and repeat the third
command.

## How the reviewer is built

Three parts, kept apart by privilege, so that no code under review shares a
process, a container or a network with a credential.

- The **poster** is `review/run-review`. It holds the App key. It fetches the
  pull request, decides the tier from the base commit's tier file, and posts the
  check `independent-review` on the exact head commit. It never runs the model and
  never runs the pull request's code.
- The **reviewer** is `claude -p` in a container that holds only the OAuth token.
  Its tools are Read, Grep and Glob over a read-only copy of the head commit, plus
  one tool, `run_proof`. The copy has no `CLAUDE.md`, `.claude`, `.mcp.json` or
  symlink that points outside it, and the diff of those files is given to the
  reviewer as data. The reviewer's MCP configuration is fixed by the poster and
  `--strict-mcp-config` stops anything else being loaded.
- **`run_proof`** runs the reviewer's command in a separate throwaway container
  with no network, no credential, a fresh copy of the head commit, a 120 second
  limit, a 1 GiB memory limit and no root filesystem writes. The worktree is mounted
  read-only and copied into a 512 MiB memory-backed folder, so a proof can neither
  change the worktree nor fill the runner's disk. It returns the output and the exit
  status. The reviewer asks through a shared folder, and the poster runs the proof,
  so the reviewer never touches Docker.
- The **egress proxy** is a small container, started by the poster from the
  reviewer image, that is the reviewer's only way out. The reviewer's network has
  no route to the internet. The proxy tunnels HTTPS only to hosts on its allowlist,
  and logs every refusal.

Build the two images once on the runner box (the proof image is where each
repository's toolchains go, and it runs with no network, so a dependency that a
repository does not vendor must be in the image):

```
docker build -f review/docker/reviewer.Dockerfile -t backbar-review-reviewer:1 review/docker
docker build -f review/docker/proof.Dockerfile -t backbar-review-proof:1 review/docker
```

### How the token is kept from the model

The token never appears in the reviewer's environment. The poster sends it on the
container's input, a small shell reads it into a file descriptor, and `claude` is
started with `CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR=3`, so `/proc/self/environ`,
`/dev/fd/../environ` and the command line hold nothing. The reviewer's Read tool
is also denied `/proc`, `/dev`, `/run`, `/sys` and `/etc`. As a last check the
poster discards any reply that contains the token as it is, reversed, in hex, in
base64 (at any alignment) or split with spaces.

### The network

The reviewer runs on an internal Docker network with no route out, with
`HTTPS_PROXY` pointing at the egress proxy. The proxy allows `api.anthropic.com`
on port 443 and nothing else, and the reviewer is started with the traffic that
is not needed turned off (`CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC`,
`DISABLE_TELEMETRY`, `DISABLE_ERROR_REPORTING`, `DISABLE_AUTOUPDATER`).

I could not confirm offline that `api.anthropic.com` is the only host that
`claude -p` needs with a `claude setup-token` token. Strings in the 2.1.340 binary
also name `platform.claude.com`, `claude.ai` and a telemetry vendor, and I expect
none of them to be needed. If the first real run fails because a host is missing,
the failed check names the hosts the proxy refused, and you add one with
`REVIEW_PROXY_ALLOW=host1,host2` and restart the service. The check stays failed
until then, which is the safe result. `--reviewer-network-unrestricted` puts the
reviewer on Docker's bridge instead. It prints a warning and marks every check it
posts, and it should be used only to find a missing host.

### The limits that remain

- The poster uses Docker, so the service user can start containers, which is
  powerful. The poster is Machine code from one pinned commit and runs none of the
  pull request's code. The runner checks that it is running from a clean checkout
  of the commit named in `REVIEW_MACHINE_SHA` and refuses to start otherwise.
- The proof container has no network, so a dependency that a repository neither
  vendors nor has in the proof image cannot be fetched.
- Not yet run against the real model, and so unconfirmed: `--max-turns`,
  `--permission-mode dontAsk`, `--strict-mcp-config`, the `Read(//dev/**)` style of
  deny rule, `CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR`, and the proxy's host list.
  If the first real run is rejected for any of them, the check fails and the pull
  request stays blocked, which is the safe result.

## What each repository lists

Each repository keeps `.backbar/review-tiers`, a list of glob paths, one per
line, that are second tier. Everything else is first tier and passes at once
with "first tier: no review needed".

```
# A comment starts a line. Blank lines are ignored.
internal/session/**
deployd/**
internal/server/signin*.go
```

A pattern is anchored at the repository root and has no spaces. `*` and `?`
stay within one path segment. `**` must be a whole segment and matches any
number of folders. A trailing `/` means everything under that folder. There is
no negation. Check a file with:

```
python3 review/tiers.py .backbar/review-tiers --root .
```

The reviewer reads the file from the pull request's base commit, so a change
cannot remove its own path from the list. A change to the file, to
`.github/workflows/`, to `.github/CODEOWNERS` or to `review/` is always second
tier. If the file is missing or invalid on the base commit, every change is
second tier.

## What a review does

The reviewer starts with no summary from the author, only the diff and the
files, and follows `review/prompt.md`. It proves each finding by running a test
or a command through `run_proof`, and it gives either "merge" or "fix first",
with the file and line of each finding. On a later push it runs the earlier
proofs again.

- If the reply has no verdict, an unreadable verdict, anything that is not JSON,
  or runs out of time or turns, the check fails and the pull request stays blocked.
- A commit that already has a completed check from the App is never reviewed
  again. A new push is a new commit with no check.
- After three fix-first reviews on one pull request, the poster posts "Escalated
  to the owner" and spends no more. The count comes from the App's own record of
  the pull request, so a force-push or a reopen does not reset it. Setting
  `REVIEW_NTFY_URL` also sends you an ntfy message at that point.

Each review is capped at 40 model turns and 20 minutes, whichever comes first,
and at 30 proofs of 120 seconds each. Change them with `--max-turns`,
`--timeout` and `--proof-timeout`.

## The service (a sketch for the coordinator)

Nothing here is deployed. The service polls each repository every two minutes
and reviews any open, non-draft pull request whose head commit has no check. It
runs from a checkout of Machine at the pinned commit:

```
git -C /opt/machine checkout --detach THE_MACHINE_COMMIT
```

```
[Unit]
Description=Backbar independent reviewer (poll)
After=network-online.target docker.service
Requires=docker.service

[Service]
User=reviewer
EnvironmentFile=/etc/backbar-review/env
Environment=REVIEW_STATE_FILE=/var/lib/backbar-review/state.json
ExecStart=/opt/machine/review/run-review --poll backbar-dev/machine backbar-dev/interlock backbar-dev/circuit
Restart=on-failure
RestartSec=60
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
ReadWritePaths=/var/lib/backbar-review

[Install]
WantedBy=multi-user.target
```

The environment file holds `CLAUDE_CODE_OAUTH_TOKEN`, `REVIEW_APP_ID`,
`REVIEW_APP_PRIVATE_KEY_FILE` and `REVIEW_MACHINE_SHA`, and never an
`ANTHROPIC_` variable. The state file records every commit the poster has
judged, and it must survive restarts. To move to a newer reviewer, review and
merge the change to `review/`, check out the new commit and change
`REVIEW_MACHINE_SHA`.

## For the coordinator: the ruleset commands

Run these only after the owner has completed steps 1 to 3, the service is
running, and a trial pull request shows a passing `independent-review`. `APP_ID`
is the numeric App ID. The bypass actor is the same one the repositories'
existing rulesets use, the repository administrator role, who may bypass only
through a pull request. That is how a pull request that has failed three reviews
reaches the owner.

```
APP_ID=THE_APP_ID
for repo in backbar-dev/machine backbar-dev/interlock backbar-dev/circuit; do
  gh api -X POST "repos/$repo/rulesets" --input - <<JSON
{
  "name": "main: independent review",
  "target": "branch",
  "enforcement": "active",
  "conditions": { "ref_name": { "include": ["~DEFAULT_BRANCH"], "exclude": [] } },
  "bypass_actors": [
    { "actor_id": 5, "actor_type": "RepositoryRole", "bypass_mode": "pull_request" }
  ],
  "rules": [
    {
      "type": "required_status_checks",
      "parameters": {
        "strict_required_status_checks_policy": false,
        "do_not_enforce_on_create": false,
        "required_status_checks": [
          { "context": "independent-review", "integration_id": $APP_ID }
        ]
      }
    }
  ]
}
JSON
done
```

To check the result, and to remove a ruleset that was added by mistake:

```
gh api "repos/uppertoe/vps-base-template/rulesets" --jq '.[] | {id, name, enforcement}'
gh api -X DELETE "repos/uppertoe/vps-base-template/rulesets/RULESET_ID"
```

The tests for all of this run without secrets or model usage, and need only
Docker and the `python:3.13-alpine` image (it makes two networks and one small
container named `backbar-review-proxy`, which it removes afterwards): `python3 review/tests/test_review.py`.
