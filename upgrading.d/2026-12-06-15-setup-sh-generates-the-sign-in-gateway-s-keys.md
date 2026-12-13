## 2026-12-06 — setup.sh generates the sign-in gateway's keys

Auto-apply: yes

`bash scripts/setup.sh gateway-keys` writes the gateway's `SESSION_SECRET`
and `DATA_ENCRYPTION_KEY` into `secrets/apps/auth/.env.sops`, each from its
own `openssl rand -hex 32`, without showing either value. A key that is
already set is left unchanged. Where the file has a `SESSION_SECRET` but no
`DATA_ENCRYPTION_KEY`, the script stops, because a gateway that has already
run stored its secrets under a key derived from `SESSION_SECRET`; it carries
on only with `--new-gateway`. A second gateway's keys are written with
`gateway-keys auth-<name>`. The checklist (`bash scripts/setup.sh`) now
reports a missing key when `apps/auth` is enabled.

Nothing changes on the host. A server whose gateway already sets both keys
needs no action.
