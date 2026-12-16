## 2026-12-17 — A backbar.yaml copy's Caddy site is written from its routes

Auto-apply: yes

`render-backbar-compose.py` now also writes each copy's Caddy site,
`apps/<copy>/<copy>.caddy`, from `routes` and the grants, as A3 and A9 of
the definition describe (`scripts/server/backbarproxy.py`). The site refuses
a path outside the app's list, a dot segment and a `_method` query key before
it tries any route. Each address and folder has one handle, chosen by the
request's path alone, and a method that no route on it allows is answered
405 inside that handle, whether the route is guarded or not. Every matcher is
a case-sensitive expression on the raw request target. Public routes,
webhooks and openings answer only their exact spelling, and an opening
address answers without a final slash. Every other route, including a card
page that is not an opening, answers its name in any letter case, with a
format suffix or a final slash.

`render-caddy-routes.sh` bundles the site as it bundles any app's snippet.
The guard checks for a hand-written snippet do not apply to it, because its
gates come from `backbar.yaml`, which `check-backbar.py` checks, and the
server's CI and the deploy both refuse a site that differs from a fresh
render. A snippet that carries the generated header without a `backbar.yaml`
beside it is refused. The bundle defines A9's cookie rename once for every
such copy, and each copy's access log leaves out its webhooks' check
headers. `render-app-roles.sh` takes a copy's records in the roles manifest
from its `backbar.yaml`: its roles, its label, its card roles and its card
pages.

No server runs a copy yet, so nothing changes on a server until a copy is
declared. When the first one is, run
`python3 scaffold/scripts/server/render-backbar-compose.py` and
`bash scaffold/docker/render-caddy-routes.sh`, then commit both results. A
webhook with a header check refuses every delivery until Caddy's environment
holds its secret, under the variable named in the comment above the copy's
site, and Machine does not yet supply that variable.
