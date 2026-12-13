## 2026-12-07 — Renovate comments instead of merging, so only the named-check gate merges

Auto-apply: no — set "automergeType": "pr-comment" at the top of the server's renovate.json5 (docs/04, "Push to deploy for a first-party app")

Renovate's own run merged a pull request marked for automerge once every
check it could see had passed. That path never read Renovate Automerge's
`REQUIRED_CHECKS`, so a pull request the gate held because a required check
had never run would still be merged by Renovate's next run. With
`"automergeType": "pr-comment"`, Renovate comments on the green pull request
instead of merging it, and its description still says
"🚦 **Automerge**: Enabled.", so the gate merges it. Both were shown on a
throwaway repository with Renovate 41.173.1: Renovate commented
`automergeComment` and left the pull request open, and the gate merged it
once its named check had passed. The scaffold's own `renovate.json5` now sets
it, and `check-renovate-config.py` warns while a server's config lets
Renovate merge by itself.

**Operator actions.** Add `"automergeType": "pr-comment",` at the top level
of the server repository's `renovate.json5`, beside `"labels"`. Then
`bash scripts/check-server-files.sh` should print no warning that Renovate
may merge by itself. Do this only on a server whose Renovate Automerge
workflow is in place, which every server made from the instance template
has.
