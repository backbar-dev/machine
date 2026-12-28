## 2026-12-30 — The sign-in gateway with guard contract 7

Auto-apply: yes

- Machine is now tested with the sign-in gateway that was built from Interlock
  `⟨commit⟩`. Its `auth.caddy` has guard contract 7.
- A server that still has contract 6 keeps working.

**Operator actions.** The server must first run Machine's release of 29 December
2026 or a later one. When that deploy has finished, take the new sign-in gateway
in one commit:

- in `apps/auth/docker-compose.yml`, change the image line to
  `image: ghcr.io/backbar-dev/interlock:sha-⟨commit⟩@⟨digest⟩`;
- replace `apps/auth/auth.caddy` with that version's `deploy/auth.caddy`, and
  keep the server's own lines, such as the `scaffold-lint` comment;
- in `.scaffold-server.yml`, change `gateway_ref` to `⟨commit⟩`;
- on a server with a demonstration gateway, take its image line from
  `scaffold/docs/templates/auth-demo/docker-compose.yml`;
- run `bash scaffold/docker/render-caddy-routes.sh` and commit `.generated`.

To go back, revert that commit first, and Machine only after that.
