## 2026-12-07 — Renovate Automerge requires named checks on the current head

Auto-apply: yes

Renovate Automerge used to merge a Renovate pull request when every check it
could see had passed, so a check that never started, or was skipped, did not
hold the merge. The workflow now carries an explicit list of required checks
(`REQUIRED_CHECKS`): Static Checks and Compose Smoke from `ci.yml`, and the
app image scan from `container-security.yml` when the pull request changes an
app's compose file. Each must have passed on the pull request's current head
commit, from GitHub Actions and from that workflow file. A required check
that is missing, skipped, neutral, cancelled, failed, still running or from
an older commit holds the merge. The workflow reads the head again just
before merging and names that commit in the merge, so GitHub refuses the
merge if anything was pushed in between (docs/04, "Push to deploy for a
first-party app").

**Operator actions.** None. The scaffold bump writes the new workflow
through `check-server-files.sh --fix`. A server whose CI jobs carry other
names would hold every Renovate pull request; the held pull request's
Renovate Automerge run says which check it is waiting for.
