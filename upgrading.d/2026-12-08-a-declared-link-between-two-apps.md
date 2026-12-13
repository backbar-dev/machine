## 2026-12-08 — A declared link between two apps

Auto-apply: yes

An app that listens for another app can now declare who may reach it, with
`# scaffold-link-from: <caller> <port> <purpose> -- <why>` in its
`docker-compose.yml` or snippet (docs/04, "A link between two apps"). The
renderer gives each linked pair an internal network that only the two web
services join, never Caddy, in `.generated/caddy/app-links.yml`, and lists
each declaration in `.generated/caddy/app-links.tsv`. The deploy check
(`render-egress.py --verify`) reads the markers again and refuses an
undeclared link network, a link that is not internal, and a link joined by
anything but its two apps. The compose audit takes `--app-links` and checks
the running link networks in the same way.

A server with no marker renders exactly as before, so nothing changes until
an app declares a link.

**Operator actions.** None. After bumping the scaffold, run
`bash scaffold/docker/render-caddy-routes.sh` as usual; it writes nothing new
unless an app carries a marker.
