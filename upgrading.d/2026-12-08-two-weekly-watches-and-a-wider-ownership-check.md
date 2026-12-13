## 2026-12-08 — Weekly watches for the web-flow key and domain expiry, and a wider ownership check

Auto-apply: yes

Two scheduled workflows in this repository now send an ntfy alert: one when
GitHub's published web-flow key differs from `deploy_github_webflow_fingerprints`
or an allow-listed key is within 60 days of expiry, and one 60 days before a
domain listed in `docs/external-dependencies.yaml` expires. Neither runs on a
server.

`check-ownership.py` now reads every `*.sops` file under `secrets/`, and every
`secrets.NAME` a workflow uses, and warns about each that `vault.yaml` does not
list under the new `secrets` and `workflow_secrets` keys. `vault.yaml` also
accepts a `domains` list. These are warnings only, so no server's CI changes
state. No operator action is needed. A server that keeps a register can pass
`--enforce-secret-register` to make the two secret findings errors.
