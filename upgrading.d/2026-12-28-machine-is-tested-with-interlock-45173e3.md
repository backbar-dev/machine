## 2026-12-28 — Machine is tested with Interlock 45173e3

Auto-apply: yes

Machine is now tested with the sign-in gateway that was built from Interlock
`45173e37`. The image check in a server's CI no longer warns about that image.
It warns about the earlier one, from `acd19f1c`. The gateway's guard contract
stays 6, and its `auth.caddy`, settings and database have not changed.

In the demonstration build, a visitor now goes straight in as the member, and
`/demo/switch` changes to the administrator and back. An app shows the link for
it when its `DEMO_SWITCH_URL` is set (docs/07).

**Operator actions.** None is needed for this update. If your server still pins
the gateway from `acd19f1c`, change these two values in one commit:

- in `apps/auth/docker-compose.yml`, the image's tag and digest, so that the
  line reads
  `image: ghcr.io/backbar-dev/interlock:sha-45173e372a3f7e4aff4bc57e373e6fc62e4700f3@sha256:377ed4056465e0249ac857b9eb19574c9b95cba036b84a0efde0e33e326bc375`;
- in `.scaffold-server.yml`, `gateway_ref` to
  `45173e372a3f7e4aff4bc57e373e6fc62e4700f3`.

On a server with a demonstration gateway, take its image line from
`scaffold/docs/templates/auth-demo/docker-compose.yml` in the same commit.
