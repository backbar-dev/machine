# Server tooling: one canonical set, carried by the pointer

Everything a server repo runs against itself in CI, and every operator script
it ships, lives in this scaffold. A server repo carries only thin copies that
GitHub or an operator needs to find in the repo itself, and a check keeps
those copies equal to the scaffold's. Bumping the `scaffold` pointer therefore
carries a tooling fix to every server; nothing is patched per repo.

## What lives where

| In the scaffold | In each server repo |
|---|---|
| `scripts/server/*.sh`, `*.py`, `lib/` : the checks and operator scripts (image pins, template consistency, compose smoke test, forward-auth test, update pipeline, setup, provision, restore, `set-app-secret.sh` for one SOPS setting, the AWS setup helpers) | `scripts/<same name>` : a five-line shim that sets `SERVER_ROOT` and runs the scaffold's copy, so `bash scripts/check-image-pins.sh` works unchanged |
| `.github/workflows/server-ci.yml`, `server-secret-scan.yml` : reusable workflows holding the jobs | `.github/workflows/ci.yml`, `secret-scan.yml` : the triggers only, each calling the scaffold's workflow at the commit the submodule is at |
| `server-files/` : the canonical copy of every server-side file above, plus `deploy-ping.yml`, `renovate-automerge.yml`, the optional `codeql.yml`, `scorecard.yml` and `update-pipeline-freshness.yml`, `ansible.cfg`, `Caddyfile.local`, `docker-compose.override.yml.example`, and the `.gitignore` block | the same files, byte for byte |
| `server-files/MANIFEST` : which files, and how closely each must match | `.scaffold-server.yml` : this server's choices |
| [Hosting and handover templates](templates/) | Hosting record in `compliance/`, `vault.yaml` in the repository root and `accounts.yaml` in each app's folder |

Per-server content stays per server: the `include:` list in
`docker-compose.yml`, `apps/`, `ansible/audit-exceptions.yml`,
`scripts/update-pipeline-state.json`, `.env.example`, `renovate.json5`'s
first-party package list, the compliance pack and any design docs.

The optional weekly update check skips Theatre itself. An instance must
name its own repository, its runner, its Renovate bots and the maximum
inactivity period in `scripts/update-pipeline-state.json`. List the app
repositories, using `"app_repos": []` only on a server with no apps. An
incomplete record fails before the fleet check. If the check cannot
read a required repository, it reports incomplete coverage and exits
with status 2. Only confirmed drift opens an issue and takes precedence
with status 1.

## The check

```bash
bash scripts/check-server-files.sh          # report drift; exit 1 if any
bash scripts/check-server-files.sh --fix    # write the canonical copies
```

The CI workflow runs the check first, so a server whose copies have drifted
fails CI with the command that fixes it. The manifest kinds are `exact`
(byte for byte), `ref` (byte for byte except that the workflow's
`@<commit>` must be the submodule commit), `block` (the canonical text must
appear verbatim; the server may add lines, as it does for `.gitignore`),
`optional` (if present, exact), `seed` (copied once, then the server's
own) and `retired` (a file the scaffold used to ship: it must be absent, and
`--fix` deletes it, since a pointer bump cannot).

Three things the check holds that `--fix` cannot write, because they are the
server's own text. The `.gitignore` must still ignore the secret paths the
canonical block exists for (`.env`, an app's `.env`, `backup/config.env`, an
old recovery bundle, the compose override, `ansible/hosts`) once the server's own
lines below the block have been read; a later `!.env` is reported and must be
removed by hand. A workflow under `.github/workflows/` that the manifest does
not name is listed, with any write permission it asks for, and is refused if
it runs on `pull_request_target`. And `.scaffold-server.yml` must carry only
the documented keys, with `true` or `false` written exactly and a
40-character commit for `gateway_ref` whenever `gateway_chain` is true,
since the shared CI reads the file with a plain parser and a value it cannot
read would turn a check off without a word.

During the repository move, `gateway_repo` may name only
`uppertoe/vps-scaffold-auth` or `backbar-dev/interlock`. Omitting it keeps
the old repository. Change it together with `gateway_ref`; a commit hash
from the old history does not identify a commit in the new repository.
CI runs the suite only at a commit in that repository's `main` history.

`pins/interlock.json` records the suite used by the server template and
the image used by Machine's tests. Machine checks the image's provenance
against the recorded source. The server operator chooses the running
gateway image by digest in `apps/auth/docker-compose.yml` and keeps the
suite at the corresponding commit. The server's CI warns when that image
differs from the recorded one, and the check still passes. Creating a server sets up the CI
configuration. It does not install the gateway or replace an existing
server's choices.

The shared CI runs every check from the scaffold submodule itself
(`scaffold/scripts/server/<name>`, with `SERVER_ROOT` set to the server's
checkout), never through the server's `scripts/` shims. The shims exist for
operators at the keyboard; in CI they are files the drift check compares, and
a shim edited in the pull request must not be what runs the drift check.

## Backup coverage

`check-server-files.sh` also lists the named volumes that the apps declare,
and warns about each volume that no backup service covers. For each copy,
`backup.plan` lists what to save. The copy's [service file](13-secrets.md)
supplies the destination. The report shows `NOT BACKED UP` for a volume
listed only in a plan without a service file. If the server already has a
backup configuration but the copy lacks a service file, the check fails.
GitHub shows the findings on the pull request.

A volume is covered when a backup service's `BACKUP_PATHS` names the
volume's directory (`/var/lib/docker/volumes/deploy_<volume>/_data`, or a
path inside it), or when a database service's `CONTAINER_NAME` is the
container that mounts the volume. CI holds no key for the SOPS files, so in
CI a service named after the app covers all of that app's volumes. On your
laptop, sops decrypts the service files in memory and the check reads the
paths themselves, so it also reports a volume that the app's own service
leaves out. Set `BACKUP_COVERAGE_NO_DECRYPT=1` to skip the decryption.

The check also warns about a service that backs up only a folder for an app's
own copies, such as `.../_data/snapshot`
([09-recovery.md](09-recovery.md#a-backup-of-the-apps-own-copy)).

If a volume holds nothing that needs keeping, such as a cache or files
rebuilt from git, list it in `backup/exempt-volumes.txt` with the reason:

```
# volume        reason
myapp_cache     a cache that myapp fills again on start
sites_www       the published sites, rebuilt from git on start
```

Each line names one volume as the app's compose file names it, followed by
the reason. The check warns about a line without a reason, and about a line
for a volume that no app declares.

The volumes behind a demonstration gateway are never backed up (docs/07, "The
reset"). They need no line in that file, and the check fails when a file in
`backup/services/` names the path of one.

To list every volume with its status, run:

```bash
python3 scaffold/scripts/server/check-backup-coverage.py --report
```

The check reads only the apps' compose files, so Caddy's volumes are not
listed. `caddy_data` holds the certificates, which Caddy requests again after
a rebuild.

## How a server's CI chooses what to run

The shared CI reads `.scaffold-server.yml` in the server repo:

```yaml
gateway_chain: true        # run the gateway's end-to-end suite against apps/auth/auth.caddy
gateway_repo: uppertoe/vps-scaffold-auth  # optional; backbar-dev/interlock during the move
gateway_ref: <commit>      # exact commit in gateway_repo; bump with the gateway image
image_provenance: true     # first-party digests must come from their source repo's main, and its CI must have passed
secrets_sops: true         # secrets/*.sops must be encrypted; no env file tracked
declarations_enforced: false   # a host an image declares beyond its scaffold-egress marker warns; true holds the image back
image_signing_enforced: false  # a first-party image with no declaration warns; true holds it back
```

`declarations_enforced` and `image_signing_enforced` are read by the app
declaration check, in CI and before each deploy on the box (docs/04, "What an
app may declare"). The CI step reads each first-party image's label from the
registry and fails the pull request on anything the box would hold back.

The forward-auth test runs whenever `apps/auth/auth.caddy` exists. The
template consistency check requires the gateway app (`apps/auth/` and its
include line in `docker-compose.yml`, live or commented) only when
`.scaffold-server.yml` is absent or sets `gateway_chain: true`; a server that
sets it to `false` runs no scaffold gateway and may carry no `apps/auth/`. The
optional workflows (CodeQL, Scorecard, update-pipeline freshness) run on a
server only if that server carries the file; a server short of Actions
minutes leaves them out, and the check still verifies the ones it has.

The caller that takes a secret (`ci.yml`)
passes `GHCR_READ_TOKEN` by name and nothing else. The reusable workflows
declare that one secret as optional, so a server without the token still
runs them with the repository's own token, and the server's other secrets
(deploy tokens, cloud keys) never reach a job that runs images from a pull
request.

The compose smoke test checks the CIS Docker section 5 block twice: once as
declared, over every service in the resolved compose config, with the same
checker and the same exceptions register `audit-compose.yml` uses on the
host, and once at runtime on the containers it starts. A new app whose
compose file lacks the block therefore fails the pull request, and the
"every app container must carry the section 5 block" rule in a server's
CLAUDE.md is enforced before merge rather than discovered by the first audit
after deploy.

The smoke test publishes HTTP on host port 18080 and HTTPS on 18443 (TCP and
UDP). If another local service already uses a port, choose a free one for
this run. For example, run
`CI_SMOKE_HTTP_PORT=28080 CI_SMOKE_HTTPS_PORT=28443 bash scripts/ci-compose-smoke-test.sh`
in a fresh, disposable checkout without real app settings. Use a disposable
Docker host too if your stack has fixed volume names, external volumes or
writable host mounts. Each run removes its own Compose project and its
project volumes. Both port overrides are optional. The two host ports
must be distinct decimal integers from 1 through 65535.

## Action digests in the server workflows

Every `uses:` in the canonical workflows is pinned to a commit digest.
Renovate's GitHub Actions manager looks only under a repository's own
`.github/`, so a server's Renovate would otherwise bump the digests in its
copies, and the drift check would then refuse the pull request; each server's
`renovate.json5` lists the managed workflow files under `ignorePaths` for
that reason. The scaffold's own `renovate.json5` instead adds
`server-files/.github/workflows/` to the manager's file patterns, so the
digests are bumped once, in the canonical copy, with the same grouping and
automerge as the scaffold's own workflows, and reach every server through the
next scaffold bump and `check-server-files.sh --fix`.

## Why the workflow reference is a commit, not `main`

A server's `ci.yml` calls `server-ci.yml@<commit>`, and `--fix` sets that
commit to the submodule's. The jobs a server runs are therefore the ones its
pinned scaffold ships, reviewed in the server repo when the pointer moves,
and a change on the scaffold's `main` reaches no server until it is bumped
there. The scripts the jobs run come from the server's own checkout of the
submodule for the same reason.

## Bumping the pointer

```bash
git -C scaffold fetch --tags && git -C scaffold checkout <release tag>
bash scaffold/scripts/server/check-server-files.sh --fix   # writes the shims, copies and routes
git status                                                 # review what the check wrote
git add -A && git commit
```

`git add -A` after reviewing `git status`, because besides `scaffold`,
`scripts`, `.github`, `apps` and `.generated` the check may also write root files
such as `ansible.cfg`, `Caddyfile.local`,
`docker-compose.override.yml.example` and the `.gitignore` block, and seed
`.scaffold-server.yml`; a file left unstaged fails CI on drift.

The scaffold must sit at the Machine release that the preset tag names. A later
commit on Machine's main gives a warning, and CI fails for anything else. Renovate's scaffold update changes only that tag and
runs the same `check-server-files.sh --fix` as a post-upgrade task in the
branch (the shared preset holds it, allow-listed on the fleet runner), which
moves the scaffold to the release, so the pull request carries the refreshed
files. The same step renders each `backbar.yaml` copy's files and
`.generated/caddy` with the new release's renderers. If a renderer refuses, the
pull request says why and waits for a person (docs/12, "What the scaffold bump
runs").

## Adding a shared script

Put it in `scripts/server/`, find the server root as the others do
(`ROOT_DIR="${SERVER_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)}"`),
add a shim under `server-files/scripts/` and a line to `MANIFEST`. The
scaffold's own CI shellchecks both.
