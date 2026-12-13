## 2026-12-06 — make cis-scan checks the hardening on a fresh VM

Auto-apply: yes

`make cis-scan` builds a fresh Ubuntu 24.04 VM with Lima, applies the scaffold
inside it with the servers' own pinned Ansible, scans it with the pinned CIS
content, compares every rule with `ansible/cis/expected-results.tsv` and
deletes the VM (docs/06, "Checking a hardening change"). A pull request that
changes the hardening updates the expected results in the same pull request.

**Operator actions.** None. Nothing on a server changes.
