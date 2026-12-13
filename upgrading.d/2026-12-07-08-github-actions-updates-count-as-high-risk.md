## 2026-12-07 — GitHub Actions updates count as high risk

Auto-apply: no — in the server's renovate.json5, replace the github-actions automerge rules with the two rules below, so that no Actions update is automerged

An action runs with the workflow's token and the repository's secrets, and
whoever controls an action's repository can move a tag to another commit, as
happened in the tj-actions compromise (March 2025). The scaffold's
`renovate.json5` therefore no longer automerges any GitHub Actions update.
A new Actions release waits 14 days before Renovate proposes it, and a
person reads and merges each pull request. A digest update on an unchanged
version, which means a moved tag, opens at once for a person to read. The
images that workflows run (the Trivy scanner) are now in their own group,
"workflow tool images", and are not automerged either. Container image
digests elsewhere still automerge once CI passes.

`check-scaffold-invariants.py` now refuses any `uses:` in the scaffold's
workflows, or in the copies it ships to servers, that is not pinned by a full
commit SHA. `check-renovate-config.py` warns, without failing, about a
server rule that automerges Actions digest updates, or Actions releases after
less than 14 days. The instance template's rules ("Automerge action
pin/digest updates immediately" and "Automerge github-actions version bumps
incl. majors (3-day settle)", described as low risk) do both, so
`check-server-files.sh` prints two warnings until they are replaced.

**Operator actions.** In the server repository's `renovate.json5`, delete
the two github-actions rules named above, and the comment above the second,
then add these two rules in their place:

```json5
    {
      "description": "GitHub Actions updates are high risk: never automerged",
      "matchManagers": ["github-actions"],
      "automerge": false,
    },
    {
      "description": "GitHub Actions releases wait 14 days",
      "matchManagers": ["github-actions"],
      "matchUpdateTypes": ["major", "minor", "patch", "replacement"],
      "minimumReleaseAge": "14 days",
    },
```

Then run `bash scripts/check-server-files.sh`, which should print no
Renovate warning.
