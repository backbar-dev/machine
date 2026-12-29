## 2026-12-30 — A person merges the image digests of Machine's workflows

Auto-apply: yes

- In Machine's own repository, Renovate proposes a new digest of an image that a
  workflow runs 14 days after the last push of its tag. A person merges it. Before,
  the wait counted from the day the pull request was opened, although Renovate
  replaces a digest in the same pull request.
- Renovate Automerge no longer measures a wait for the label `staged-by-pr-age`. A
  pull request with that label waits for a person, also on a server whose own
  `renovate.json5` adds it.
- A digest rule in a server's own `renovate.json5` may set `minimumReleaseAge` when
  the same rule says `"minimumReleaseAgeBehaviour": "timestamp-required"`. Renovate
  then holds every digest that it has no date for.

**Operator actions.** None. The scaffold update writes the new
`.github/workflows/renovate-automerge.yml`.
