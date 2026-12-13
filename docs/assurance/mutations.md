# Security mutation catalogue

A security check earns trust only if it fails when the control it guards is
missing. The catalogue proves that for each control it lists: a throwaway
change turns the control off, and the check meant to catch it must then fail.
A change that the check does not catch is a gap in the check, and the run
fails.

The catalogue is `scripts/mutations/catalogue.tsv`, and
`scripts/mutations/run.sh` runs it. The Security Mutations workflow runs it
every Monday, after each release tag, and on any pull request that changes
the catalogue. Each run's summary lists every mutation as caught, not caught,
pending, or broken.

## How a run works

For each active row, the check first runs on the repository as it is and
must pass, because a failing check proves nothing about a mutant. The
mutant then runs in a throwaway copy, and the check must fail with the
failure the mutation should cause. A check that fails for some other reason
is reported as broken rather than caught.

| Mutation | What is turned off | The check that must catch it |
|---|---|---|
| `compose-cap-drop` | `cap_drop: [ALL]` on the Caddy service in `docker/caddy.base.yml` | audit-compose, run on the compose file, must report the missing control |
| `guard-header-strip` | the header deletions in the `strip_client_identity` snippet of the gateway's `deploy/auth.caddy` | `ci-forward-auth-test.sh` must find a client's identity header reaching the app |
| `deploy-unsigned` | the signature on the commit being deployed | the deploy gate (`vps-release`) must refuse the commit |
| `deploy-untrusted` | the trust in the signer: the commit is signed by a key not in `allowed_signers` | the deploy gate must refuse the commit |

Three controls are listed as pending, each with its reason in the catalogue.
The image-label mutation waits for the app declarations check (#259) to
reach main, and the faillock and audit-rule mutations wait for the CIS
v2.0.0 stack, which owns the live-state checks they test.

## Running it by hand

`bash scripts/mutations/run.sh` runs every active mutation, and
`bash scripts/mutations/run.sh deploy-unsigned` runs one. `--list` prints
the catalogue. The run needs Docker with Compose, and reads the gateway's
`deploy/auth.caddy` from `backbar-dev/interlock` unless
`MUTATION_AUTH_CADDY` names a local copy.

## Adding a control

Add a row to the catalogue, then add a `baseline_<id>` and a `mutant_<id>`
function to `run.sh` (with the dashes of the id written as underscores). The
mutant should change only a throwaway copy and should pass its check's output
to `caught_by` with the failure it expects. `run.sh` refuses to start when an
active row has no functions or a function has no row.
