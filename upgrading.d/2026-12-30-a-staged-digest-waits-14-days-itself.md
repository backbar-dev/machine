## 2026-12-30 — A staged pin waits for its own 14 days

Auto-apply: yes

- Renovate Automerge holds a pull request with the label `staged-by-pr-age` until
  it has proposed the same pins (image digests and action commits) for 14 days.
  Before, it counted from the day the pull request was opened, although Renovate
  replaces a digest in the same pull request.
- A rebase does not restart the 14 days, and a newer pin does.
- A pull request whose history cannot be read, or that adds no such pin, waits for
  a person.
- Only Machine's own repository sets the label. A server is affected when its own
  `renovate.json5` adds it.

**Operator actions.** None. The scaffold update writes the new
`.github/workflows/renovate-automerge.yml`.
