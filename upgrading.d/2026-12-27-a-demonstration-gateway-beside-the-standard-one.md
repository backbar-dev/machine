## 2026-12-27 — A demonstration gateway beside the standard one

Auto-apply: yes

- A server whose class is `public` can run the sign-in gateway's demonstration
  build in one second gateway, while `apps/auth` keeps the standard build. The
  inventory names that gateway with `provision_demo_gateway: auth-<name>`
  (docs/07, "A demonstration gateway beside the standard one").
  `provision_demo_server: true` keeps its meaning, for a server that is wholly
  a demonstration.
- The deploy refuses a release that puts an app without the
  `scaffold-data-fictional` marker behind that gateway, an app or a route on both
  sides, or a name that a container or a volume of the other side has on the server.
  The renderer labels what is on the demonstration side
  (`.generated/caddy/demo-side.yml`).
  Every route of such a server must name a service and its port, so a standard
  app's route to another host is refused too. It holds back an app that shares a volume, a network, a mounted
  file or a secret with the other side.
- The deploy refuses the whole release, where it used to hold back one app,
  when a second gateway runs the demonstration build and the inventory does not
  allow it.
- An app that carries the `scaffold-data-fictional` marker where it does not
  count is now held back even when its image carries no declaration.
- The check after a deploy that sends the gateway a session of its own no
  longer picks a site that belongs to a second gateway.

**Operator actions.** None, unless the server is to run a demonstration
gateway. That needs the release tree (`deploy_release_tree: true`), and the host layer of this release must be applied before
the inventory names the gateway. Until then the deploy can give the server's
alert token to both gateways, and it then holds back the demonstration
gateway, because the two share a secret.
