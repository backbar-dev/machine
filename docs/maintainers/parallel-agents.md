# Running agents in parallel

Backbar is built by many AI agents working at once; on 2026-12-07 about
fifteen were running against these repositories. Parallel work goes well only
when no two changes have to touch the same thing. This page records the shared
hot spots found so far, the fix for each, and the working rules that follow
from them. It is for maintainers of the platform. People building apps have a
shorter version in the app template's `AGENTS.md`.

## No shared hot spots

A hot spot is anything every change has to touch: a file, a number, a
machine, a scan or a disk. Before giving work to several agents, list what the
changes have in common and remove that first. Each hot spot below was found
the hard way.

| Hot spot | What happened | Fix |
|---|---|---|
| One file at the top of every change | Every pull request added its upgrade note to the top of `UPGRADING.md`, and on 2026-12-07 that caused about a dozen rebases. | Upgrade notes become one file per change, in `upgrading.d/` (#344). Until that merges, keep both entries when rebasing, newest first. |
| The next doc number | Three pull requests each claimed `docs/23`. | New docs are named by topic, and CI refuses a new numbered doc. See "Docs by topic" below. |
| A full-history secret scan of every branch | One branch's fake key failed the secret scan on every other open pull request, three times in one day. | A pull request is scanned for its own commits and its merged tree, and the full-history scan runs daily (#340). |
| A shared test server | Agents shared one test server, so one agent's drill could disturb another's. | Each drill takes a disposable box of its own. See "Drill boxes" below. |
| The laptop's disk | The laptop reached 99% full under many worktrees, Docker images and VMs. | See "The laptop's disk and Docker cache" below. |
| A server repo's generated Caddy files | Two pull requests that each add an app both change `.generated/caddy/` and the `include:` list. | Rebase, then render again rather than merging by hand: docs/04, "Two app changes at the same time". A scaffold update renders by itself. See "Rendering a server repo's Caddy files" below. |

## Docs by topic

A new doc under `docs/` takes a topic name, such as `docs/security-lab.md` or
`docs/maintainers/drill-boxes.md`, and never the next number. Two changes
written at the same time each claim the same next number, and one of them must
then be renamed and every link to it rewritten. The numbered docs that already
exist keep their numbers, so no link to them breaks.

`scripts/check-doc-names.py` enforces the rule in CI. It holds the list of
numbered docs that existed when the rule began, and refuses any other numbered
file under `docs/`. Never add to that list. When the check refuses a file,
rename it as the message suggests and update the links to it.

## One worktree and one VM per agent

Each agent works in a git worktree of its own, on its own branch from
`origin/main`, and never in a checkout another agent is using:

```bash
git -C ~/Documents/developer/vps-base-template fetch origin
git -C ~/Documents/developer/vps-base-template worktree add \
  -b <branch> ~/Documents/developer/vps-base-template-<task> origin/main
```

An agent that needs a local VM starts its own Lima VM under a name of its own.
`make cis-scan` and `make containment` already do this, and delete the VM when
they finish. Once a branch has merged, remove its worktree with
`git worktree remove`, and run `git worktree prune` now and then.

## Drill boxes

A drill that needs a real server takes a disposable cloud box of its own,
built from the provider's blank image and deleted when the drill ends.
[drill-boxes.md](drill-boxes.md) describes the tool and the one-off setup.
Never point two agents at the same test server.

## Merging one at a time

Pull requests merge one at a time. Rebase the next pull request onto the
current main, wait for its checks, merge it, and only then rebase the one
after. A pull request that passed its checks against an older main has not
been tested against the changes merged since.

GitHub's merge queue would do this automatically, but GitHub offers it only on
repositories owned by an organisation. These repositories belong to a personal
account, so until they move to an organisation, merging stays serial and by
hand.

## No stacked pull requests

Branch each pull request from main. A squash merge of the lower pull request in
a stack closes its children or leaves them based on a branch that no longer
exists. When a change genuinely has to build on one still under review, land
it one layer at a time:

1. Merge the lower pull request.
2. Change the child's base to `main` on GitHub.
3. Rebase the child onto main, dropping the lower layer's commits, which main
   now holds as one squashed commit:
   `git rebase --onto origin/main <the lower branch's last commit> <child branch>`.
4. Force-push the child, wait for its checks, and merge it before starting the
   next layer.

## Test fixtures that never look like credentials

The secret scan and CodeQL read test code as closely as any other code. A
fixture that looks like a real key or a careless server fails them for every
pull request that carries it.

- Build a fake key, token or password at run time, for example with
  `ssh-keygen` into a temporary directory or by joining two halves of a
  string, rather than writing one into a file. A key written into a fixture
  was what failed every pull request's secret scan on 2026-12-07.
- Give a fixture server the same settings as real code where that is cheap,
  such as a TLS 1.2 minimum (e13e5a1, CodeQL's `py/insecure-protocol`).
- Where a fixture exists to do the very thing a rule forbids, such as the
  rotation test's stand-in for `docker compose config`, which prints a
  password so that the test can prove no real value reaches an argument list,
  leave its path out in `.github/codeql/codeql-config.yml` with the reason
  (c7a184f).
- Never add a gitleaks allowlist entry for a fixture that could have been
  built at run time.

## An independent review before merging access or deploy changes

A change to who can reach what, or to how a deploy or a host change is
applied, has a review by a separate agent before it merges. Give the reviewer
the branch and the code, not the author's conclusions, and ask for defensive
findings with a fix for each. On 2026-12-07 the reviews of the isolation
changes (#311, #315) and of the host transaction (#319) each found serious
faults that the authors' own tests had passed. The egress verifier, for
example, let through an app on a network written in flow style, and one with
`network_mode: "service:caddy"`. The author fixes the findings on the branch, and the fixes
are listed in a comment on the pull request.

## Acceptance rounds wait for merges

Never start a clean-room or acceptance round while merges are in flight. Round
5 of the clean-room builds ran against a stale kit because the kit's fixes had
not yet merged. Wait until the merges have landed, then start the round from
the commits on main, or from a tagged release of the kit.

## The laptop's disk and Docker cache

Many worktrees, Docker images, build caches and VMs fill the laptop's disk
quickly. Before starting a batch of agents, check the free space with `df -h`
and `docker system df`, then make room:

```bash
docker builder prune -f
docker image prune -f
limactl list        # delete VMs that are stopped and no longer needed
git worktree prune
go clean -cache     # when the Go build cache has grown large
```

Remove the worktrees of merged branches as well. A full disk fails builds and
tests in ways that look like faults in the change itself.

## Rendering a server repo's Caddy files

The owner approved option 1 below on 23 December 2026, and it is built. The
other options are proposals, and nothing in them is built.

Each server repo commits the renderer's output under `.generated/caddy/`, like
a lockfile, so that a reviewer sees the exact Caddy configuration a change
will deploy. The cost is the hot spot in the table above. Four ways to reduce
it follow, from the smallest change to the largest.

1. **Render in the Renovate scaffold bump (built).** `check-server-files.sh
   --fix`, which Renovate runs after a scaffold bump, also renders the app
   copies and the Caddy files with the new release's renderers
   (docs/12, "The rendered files"). It does nothing for two app pull requests,
   because Renovate acts only on dependency updates.
2. **A local merge driver.** A `.gitattributes` entry can name a merge driver
   that runs the renderer whenever git merges a generated file. Each clone has
   to configure the driver itself, because git does not take merge drivers
   from the repository, so agents and people would have to remember it.
3. **CI commits the rendered files to the pull request.** A workflow could
   render and push the result to the branch. That commit would be made by a
   bot rather than signed with the owner's key, so the release tree would
   have to trust the bot's signature. That widens who can put configuration
   on a server, which is a change of authority for the owner to weigh.
4. **Render on the server at deploy.** The release tree could render the
   files from the verified release, and the repository would stop committing
   them. That removes the hot spot entirely. CI would still render on every
   pull request to check the sources, but the reviewed diff would no longer
   show the rendered configuration, and the box would run the renderer as
   part of each deploy.

For app pull requests, keep rebasing and rendering. The recommendation is to
decide option 4 on its merits when the deploy engine is next changed.
