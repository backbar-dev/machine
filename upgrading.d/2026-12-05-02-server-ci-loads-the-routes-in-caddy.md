## 2026-12-05 — Server CI loads the routes in Caddy

Auto-apply: yes

Server CI gains a step, "Verify Caddy accepts the assembled routes", which
runs `scripts/server/check-caddy-adapt.sh`: the committed `Caddyfile` and
`.generated/caddy/apps.caddy` are assembled by `run-caddy.sh` in the pinned
Caddy, with no network, and adapted. A route that imports a snippet no file
defines (for example a static site's `import error_pages` on a server
without the site builder's `apps/orchestrator/orchestrator.caddy`) now fails
CI instead of stopping Caddy on the box. Nothing on the server changes. If
the new step fails on the bump, the server's routes would already have
stopped Caddy at its next restart: define the snippet it names or remove the
import, then re-render. Run it locally with
`bash scaffold/scripts/server/check-caddy-adapt.sh` (Docker needed).
