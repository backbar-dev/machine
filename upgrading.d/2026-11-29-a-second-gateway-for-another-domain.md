## 2026-11-29 — A second gateway for another domain

Auto-apply: no — re-render and commit `.generated`, and change `apps/auth/auth.caddy` before enabling a second gateway

A server can now run a second sign-in gateway for a domain that is managed
apart from the others, in an app folder `apps/auth-<name>/` whose snippet
carries `# scaffold-gateway-domains: <domain>`. docs/07, "A second gateway
for another domain", describes the setup.

The renderer now writes `vars scaffold_gateway <service>:8080` into every
site block, naming the gateway of that site. On a server with one gateway
every site names `auth:8080`, and nothing else in the bundle changes.

Operator actions:

1. Re-render and commit `.generated` (`bash scaffold/docker/render-caddy-routes.sh`).
   CI fails on drift until you do.
2. On a server with one gateway, nothing else is needed. You can change the
   guard catalogue now or later, as in step 3. Once the catalogue is
   changed, CI's role guard check also tests that each site asks its own
   gateway.
3. Before you enable a second gateway, change one line in
   `apps/auth/auth.caddy`. In the `(auth_gate_role)` snippet, replace
   `reverse_proxy auth:8080 {` with `reverse_proxy {vars.scaffold_gateway} {`.
   The renderer refuses a second gateway while the catalogue still names
   `auth:8080`. The gateway's end-to-end suite (`gateway_chain`) needs a
   `gateway_ref` whose `e2e/Caddyfile` sets `vars scaffold_gateway` on each
   site, so leave this line unchanged until such a gateway commit exists.
4. In an app's `.env`, `GATEWAY_MEMBERS_URL` should read
   `http://auth-members:8081`. The older `http://auth:8081` in docs/04 was
   wrong, because the gateway's members listener answers only on the
   `auth-members` addresses.

No host play is needed.
