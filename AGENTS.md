# Working in Machine

This repository is Machine, the component of Backbar that holds the host, the
deploy and the checks, and the one that every server repository pins as its
scaffold. [How it fits together](design-docs/how-it-fits-together.md) shows
where Machine sits among Backbar's other components.
Each server repo, created from
[Theatre](https://github.com/backbar-dev/theatre),
pins it as the git submodule `scaffold/`. A change made here reaches every
server once its pointer is bumped, so nothing in this repository is specific
to one server. If you have been asked to change one server, work in that
server's repository instead.

For a change to Machine, run `backbar guide machine` if the
[Backbar CLI](https://github.com/backbar-dev/cli) is installed. The same
guidance is in the [engineering handbook](https://github.com/backbar-dev/engineering#component-guides).

Read `README.md` for what each part of the repository does, and the numbered
guides in `docs/` before changing the part they cover. The design pages in
`design-docs/` explain why the platform is built as it is.

The [Backbar charter](https://github.com/backbar-dev/machine/blob/main/docs/charter.md) sets out the principles that every change keeps, and says which changes an agent decides alone, which need an independent review and which need the owner's approval.

[Writing for Backbar](https://github.com/backbar-dev/machine/blob/main/docs/writing.md) says how every document, rule and message is worded. Read it before writing prose that a person will read.

## Rules for a change

- Every role, wrapper and check here runs as root on servers that hold other
  people's information. Choose the narrowest change that does the job, and
  never weaken a hardening setting to make a test pass. `docs/08-security-model.md`
  names the benchmark each layer is held to and the register of accepted
  exceptions.
- A change to the host layer (`ansible/`, the wrappers and timers) needs an
  upgrade note in `upgrading.d/<YYYY-MM-DD>-<slug>.md` with an `Auto-apply:`
  line. Servers apply their own host layer and stop for a person when a note
  says `Auto-apply: no`. Say `no` only for an action a person alone can take,
  never for a review of the change (`docs/12`, "Writing an upgrade note").
  `python3 scripts/upgrading-notes.py pr-check origin/main` says whether a
  change needs one.
- A script a server repo runs lives in `scripts/server/`, with a shim in
  `server-files/scripts/` listed in `server-files/MANIFEST`. A server repo
  never edits its copy (`docs/14-server-tooling.md`).
- A role enables, starts or restarts a systemd unit only through the shared task,
  `ansible/roles/systemd-unit` (`include_role`, or `include_tasks` from a
  handler), which decides in a dry run from whether the unit's file exists. The
  lint refuses a unit task outside it and a `failed_when` or `changed_when`
  that matches on message text (`scripts/check-dry-run-traps.py`).
- Secrets never appear in a command line, a log line or a commit. Settings
  are SOPS files (`docs/13-secrets.md`).
- Each new check or behaviour has a test in `docker/tests/` or
  `scripts/tests/`, wired into `.github/workflows/ci.yml` beside its peers.

## Heavy tests run on a test box

Full Go suites, Molecule, the backup integration, end-to-end and performance runs go
to a disposable Hetzner box, never to the laptop. Quick unit tests stay local.

```bash
scripts/drillbox/drillbox test . -- bash scripts/drillbox/molecule-on-box.sh default
scripts/drillbox/drillbox test ~/path/to/repo -- go test ./...
```

The box is deleted however the command ends, lives 60 minutes at most, and is sent
no secrets. `drillbox sweep` deletes strays (`docs/maintainers/drill-boxes.md`).

## Before you finish

Run the checks CI runs that can run on this computer: `shellcheck` on every
shell script you changed, `actionlint` on any workflow you changed, the tests
in `docker/tests/` and `scripts/tests/` for the part you changed,
`python3 scripts/check-scaffold-invariants.py`, and
`python3 scripts/upgrading-notes.py check`. Commits are signed.

## A server's setup state

`scripts/server/setup.sh`, which every server repo runs as
`bash scripts/setup.sh`, reports how far a new server's setup has come. An
assistant runs it with `--json` and reads the result rather than the printed
checklist:

```json
{"schema":1,"repo":"clinic-server","complete":false,"pending":3,"next":"signing",
 "steps":[{"id":"signing","title":"2. Signed commits","state":"blocked-on-human",
   "human":true,"why":"The signing key's passphrase belongs to the person, who types it at a terminal.",
   "missing":["commits here are not signed with an SSH key ..."],
   "remediation":{"command":"bash scripts/setup.sh signing","doc":"scaffold/docs/03-provisioning-a-server.md"}}],
 "then":[]}
```

A step's `state` is `done`, `todo` (the assistant can do it) or
`blocked-on-human` (a person must act, for the reason in `why`). `missing`
holds the messages that name what is missing and how to settle it, and
`remediation` gives the exact `command` where the step has one and the `doc`
that explains it. The exit status is 0 when every step is done and 3 while
one is pending; `then` lists the provisioning commands once every step is
done. `docs/03-provisioning-a-server.md` describes each step.
