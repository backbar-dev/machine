## 2026-12-07 — A refused registry login no longer stops public images pulling

Auto-apply: yes

When a registry login in `secrets/registry/` stops working (the GHCR token
has expired or been revoked), Docker sends the refused login with every
request to that registry, so even a public image there, the gateway included,
fails to pull and every deploy stops. The deploy now offers each login to its
registry before writing root's Docker configuration (`vps-secrets-render
--drop-refused-logins`, passed by `vps-release` and `vps-deploy`), leaves out
a login the registry refuses, and sends one "Registry login refused" alert
naming the command that sets a new token. A login that cannot be checked is
kept. Nothing changes while the logins work.
