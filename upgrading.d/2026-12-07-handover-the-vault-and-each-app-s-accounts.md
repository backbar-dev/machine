## 2026-12-07 — Handover: the vault and each app's accounts

Auto-apply: yes

`check-server-files.sh` now runs `check-ownership.py` (docs/handover.md).
A server without `vault.yaml`, and an app secret that no
`apps/<app>/accounts.yaml` accounts for, are warnings, and CI still passes.
To adopt it, copy `scaffold/docs/templates/vault.yaml` to the repository's
root and name the vault item for each fixed item, then add an
`accounts.yaml` beside each app that has secrets. A fault in those files, or
anything that looks like a credential's value, fails CI. Nothing changes on
the host.
