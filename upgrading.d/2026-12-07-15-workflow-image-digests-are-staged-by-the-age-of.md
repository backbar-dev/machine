## 2026-12-07 — Workflow image digests are staged by the age of their pull request

Auto-apply: yes

A digest update of an image that a workflow runs (the Trivy scanner), which
is a rebuild of the same tag, cannot be staged by release age, because
Renovate gives a Docker digest no release timestamp. Such an update no longer
waits for a person. Renovate labels its pull request `staged-by-pr-age`, and
Renovate Automerge merges it once the pull request has been open 14 days
(`STAGE_DAYS`) and every named check has passed. A daily run of the gate
merges a staged pull request that has had no new CI run. Renovate updates
the same pull request for a newer digest, so the clock restarts only when
the pull request is recreated. A moved GitHub Actions tag stays escalated to
a person.

**Operator actions.** None. The scaffold bump writes the servers' Renovate
Automerge through `check-server-files.sh --fix`. A server's own
`renovate.json5` may add the label to any rule it wants staged this way.
