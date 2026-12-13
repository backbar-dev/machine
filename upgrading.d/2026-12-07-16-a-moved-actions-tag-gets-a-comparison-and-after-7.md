## 2026-12-07 — A moved Actions tag gets a comparison and, after 7 days, an alert

Auto-apply: yes

A moved GitHub Actions tag stays escalated (level 4), never automated. In the
scaffold repository, Renovate now opens such a pull request with the
`moved-tag` label, and the new Moved Tag Review workflow comments on it: the
old and new commit and the comparison between them, whether the new commit
is in the history of the action's default branch, whether the tag points at
it now, and whether a release points at it or its notes mention it. The
workflow reads the pull request through the API and checks out only the base
commit. Each day it sends an ntfy alert for any moved-tag pull request open
longer than 7 days.

**Operator actions.** None on a server. For the scaffold repository's alert,
the owner sets the repository secret `NTFY_URL` (and `NTFY_TOKEN` for a
protected topic); without it the alert is a workflow warning.
