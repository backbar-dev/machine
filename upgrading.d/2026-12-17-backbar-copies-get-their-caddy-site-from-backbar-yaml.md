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
render. A copy's folder may hold only that site: the bundle refuses any other
`.caddy` file in a folder with a `backbar.yaml`, a `<copy>.caddy` there that
was not generated, and a snippet that carries the generated header without a
`backbar.yaml` beside it. On every server, the bundle, the roles manifest
and `check-app-declarations.py` also refuse an app folder, or a `.caddy`
file in one, that is a symbolic link. Every site also removes a client's `Remote-*`
headers before any route, so that a public or webhook request cannot put a
name in the access log. The bundle defines A9's cookie rename once for every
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
site, and Machine does not yet supply that variable. The variable is named
from the copy and the exact path, as `docs/04-server-repo.md` describes, so
no two webhooks share one, and a name longer than 128 characters is refused.
