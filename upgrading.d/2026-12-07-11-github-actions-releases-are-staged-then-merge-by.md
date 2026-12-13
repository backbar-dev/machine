## 2026-12-07 — GitHub Actions releases are staged, then merge by themselves

Auto-apply: yes

This partly reverses the earlier entry "GitHub Actions updates count as high
risk" (owner's decision, 2026-12-07). In the scaffold's `renovate.json5`, a
GitHub Actions release, and a release of an image that a workflow runs (the
Trivy scanner), still waits 14 days. Once every check has passed, the
release now merges by itself, each in a pull request of its own, so that a
broken one holds back no other. On a server, Renovate Automerge merges only
when the named required checks have passed (the entry "Renovate Automerge
requires named checks on the current head"). A moved GitHub Actions tag
(a digest update on an unchanged version) is an exceptional supply-chain
signal, so we escalate it (level 4), don't automate it: the pull request
opens at once and a person merges it. A digest update of the Trivy image, a
rebuild of the same tag, cannot be staged by age, because Renovate gives a
Docker digest no release timestamp, so it is also merged by a person.
Actions stay pinned by commit SHA. `check-renovate-config.py` warns, as
before, about a server rule that automerges Actions digest updates, or
Actions releases after less than 14 days.

**Operator actions.** None are required. A server that applied the earlier
entry's rules merges Actions updates by hand, which remains safe. For the
staged behaviour, add `"automerge": true` to the server's rule "GitHub
Actions releases wait 14 days", and change the rule "GitHub Actions updates
are high risk: never automerged" to match only
`"matchUpdateTypes": ["digest", "pin", "pinDigest"]`.
