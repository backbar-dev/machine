## 2026-12-14 — A gateway that is off renders no sign-in site

Auto-apply: yes

The route renderer now leaves the sign-in gateway's own site,
`auth.{$DOMAIN}`, out of `.generated/caddy/apps.caddy` and
`route-access.tsv` while `apps/auth/docker-compose.yml` is commented out of
the include list. Caddy then asks for no certificate for it, and the deploy
probes no longer fail the first deploy on its 502. The guard snippets in
`apps/auth/auth.caddy` are kept either way, and a server with the gateway
on renders as before. The host layer does not change.

**Operator actions.** On a server whose gateway is off, run
`bash scaffold/docker/render-caddy-routes.sh` after the scaffold bump and
commit `.generated/`, or the drift check fails. A line for `auth.{$DOMAIN}`
in `deploy-probes.skip` is no longer needed and can be removed.
