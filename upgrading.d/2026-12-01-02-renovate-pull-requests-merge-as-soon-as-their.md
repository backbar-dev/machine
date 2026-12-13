## 2026-12-01 — Renovate pull requests merge as soon as their checks pass

Auto-apply: no — add the server repository to the Renovate runner's list and delete any `RENOVATE_DISPATCH_TOKEN` secret

Renovate merges a pull request only during one of its own runs, and only when
the checks have already passed, so first-party image updates waited a day or
more and stalled from 10 November. The new managed workflow
`.github/workflows/renovate-automerge.yml` merges a Renovate pull request
that Renovate marked for automerge as soon as every check on it has passed,
then starts Deploy Ping. It uses the repository's own token; no secret is
needed.

For push to deploy (docs/04, "Push to deploy for a first-party app"), the
server repository is listed in the servers job of the fleet's Renovate
runner (`uppertoe/renovate-runner`, `renovate.yml`).

**Operator actions:** make sure the server repository is in that list. If it
holds the secret `RENOVATE_DISPATCH_TOKEN`, delete it; only app repositories
need it. A `vps-server` topic, if one was added, does nothing and can be
removed.
