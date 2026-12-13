## 2026-11-02 — Secrets phase 1: age, sops and the server key land on every host

Auto-apply: yes

**What lands automatically on the next `site-quick.yml`:** the deploy-user
role installs `age` from the Ubuntu archive, the pinned and checksum-verified
`sops` release (`deploy_secrets_sops_version`, 3.13.3) and
`vps-secrets-render`, creates the server's age key in
`/etc/vps-scaffold/age/` (root `0400`) and prints its public key. Nothing is
decrypted until the server repo carries a `secrets/` directory.

**Operator actions:** none until the server adopts SOPS; the adoption steps
are in docs/13 "Adopting on a server".
